"""FastAPI backend for the RepoPilot AI dashboard."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..auth import (
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    normalize_email,
    validate_email,
    validate_password,
    verify_password,
)
from ..config import Settings
from ..factory import build_engine
from ..github import GitHubError
from ..models import MODE_LABELS, RepoRecord, ReviewResult, UserRecord
from ..service import ReviewService
from ..storage import AppStore, DuplicateUserError
from ..validation import comments_to_markdown

STATIC_DIR = Path(__file__).resolve().parent / "static"
CHART_FILES = {"precision_recall.svg", "false_positives_per_pr.svg", "latency.svg"}


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class RegisterRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class LoginRequest(BaseModel):
    email: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class ConnectRepositoryRequest(BaseModel):
    url: str = Field(min_length=5, max_length=500)
    token: str | None = Field(default=None, max_length=500)


class RunReviewRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    pull_number: int = Field(ge=1)
    mode: str = "llm_rag_static"
    max_steps: int = Field(default=3, ge=1, le=3)


class DemoReviewRequest(BaseModel):
    mode: str = "llm_rag_static"
    max_steps: int = Field(default=3, ge=1, le=3)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserRecord


# ---------------------------------------------------------------------------
# Dependency helpers
# ---------------------------------------------------------------------------


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_service(request: Request) -> ReviewService:
    return request.app.state.service


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> UserRecord:
    settings: Settings = request.app.state.settings
    service: ReviewService = request.app.state.service
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=401,
            detail="Not authenticated. Provide an Authorization: Bearer <token> header.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = authorization[7:].strip()
    try:
        payload = decode_access_token(token, secret=settings.auth_secret)
    except TokenError as exc:
        raise HTTPException(
            status_code=401,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    user = service.store.get_user(int(payload["sub"]))
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Account no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


CurrentUser = Annotated[UserRecord, Depends(get_current_user)]
OptionalGitHubToken = Annotated[str | None, Header(alias="X-GitHub-Token")]


def _issue_token(user: UserRecord, settings: Settings) -> TokenResponse:
    token = create_access_token(
        user.id, user.email, secret=settings.auth_secret, ttl_seconds=settings.token_ttl_seconds
    )
    return TokenResponse(access_token=token, user=user)


def _validate_mode(mode: str) -> str:
    normalized = (mode or "").strip().lower()
    if normalized not in MODE_LABELS:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown review mode {mode!r}. Expected one of: {', '.join(MODE_LABELS)}.",
        )
    return normalized


def _github_http_error(exc: GitHubError) -> HTTPException:
    status = exc.status_code
    if status == 401:
        return HTTPException(status_code=401, detail=exc.message)
    if status == 429 or (status == 403 and "rate limit" in exc.message.lower()):
        return HTTPException(status_code=429, detail=exc.message)
    if status == 404:
        return HTTPException(status_code=404, detail=exc.message)
    if status == 403:
        return HTTPException(status_code=403, detail=exc.message)
    return HTTPException(status_code=502, detail=exc.message)


def _owned_repo(service: ReviewService, user: UserRecord, repository_id: int) -> RepoRecord:
    repo = service.store.get_repository(user.id, repository_id)
    if repo is None:
        raise HTTPException(status_code=404, detail="Repository not found")
    return repo


# ---------------------------------------------------------------------------
# App factory
# ---------------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    service: ReviewService | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_directories()
    if service is None:
        store = AppStore(settings.db_path)
        engine = build_engine(settings)
        service = ReviewService(settings, store, engine)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        # Release SQLite handles so the app shuts down cleanly on Windows too.
        closers = (
            getattr(getattr(getattr(service.engine, "retriever", None), "vector_store", None), "close", None),
            getattr(getattr(service, "store", None), "close", None),
        )
        for close in closers:
            if callable(close):
                try:
                    close()
                except Exception:  # pragma: no cover - best-effort shutdown
                    pass

    app = FastAPI(
        title="RepoPilot AI",
        version=__version__,
        description=(
            "Agentic, RAG-based Python code review. Zero-configuration runs use a deterministic "
            "rule-based offline provider; configure Ollama or an OpenAI-compatible endpoint for "
            "real LLM reviews."
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.service = service
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # ------------------------------------------------------------------ pages
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Dashboard assets are missing")
        return FileResponse(index_path, media_type="text/html; charset=utf-8")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "provider": settings.llm_provider,
            "embedding_backend": settings.embedding_backend,
            "vector_backend": settings.vector_backend,
        }

    @app.get("/api/config")
    def public_config() -> dict[str, Any]:
        return {
            "version": __version__,
            "provider": settings.llm_provider,
            "model": settings.llm_model if settings.llm_provider != "offline" else None,
            "embedding_backend": settings.embedding_backend,
            "vector_backend": settings.vector_backend,
            "allow_local_demo": settings.allow_local_demo,
            "github_token_configured": bool(settings.github_token),
            "max_steps": min(max(settings.max_agent_steps, 1), 3),
            "modes": [{"id": key, "label": label} for key, label in MODE_LABELS.items()],
        }

    # ------------------------------------------------------------------- auth
    @app.post("/api/auth/register", response_model=TokenResponse, status_code=201)
    def register(body: RegisterRequest) -> TokenResponse:
        try:
            email = validate_email(body.email)
            password = validate_password(body.password)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            user = service.store.create_user(email, hash_password(password))
        except DuplicateUserError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _issue_token(user, settings)

    @app.post("/api/auth/login", response_model=TokenResponse)
    def login(body: LoginRequest) -> TokenResponse:
        email = normalize_email(body.email)
        record = service.store.get_user_by_email(email)
        if record is None or not verify_password(body.password, record.password_hash):
            raise HTTPException(status_code=401, detail="Invalid email or password")
        return _issue_token(record.user, settings)

    @app.get("/api/auth/me", response_model=UserRecord)
    def me(user: CurrentUser) -> UserRecord:
        return user

    # ----------------------------------------------------------- repositories
    @app.get("/api/repositories", response_model=list[RepoRecord])
    def list_repositories(user: CurrentUser) -> list[RepoRecord]:
        return service.store.list_repositories(user.id)

    @app.post("/api/repositories", response_model=RepoRecord, status_code=201)
    def connect_repository(
        body: ConnectRepositoryRequest,
        user: CurrentUser,
        x_github_token: OptionalGitHubToken = None,
    ) -> RepoRecord:
        token = body.token or x_github_token or None
        try:
            return service.connect_repository(user.id, body.url, token=token)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except GitHubError as exc:
            raise _github_http_error(exc) from exc

    @app.delete("/api/repositories/{repository_id}", status_code=204)
    def delete_repository(
        repository_id: int, user: CurrentUser
    ) -> Response:
        if not service.store.delete_repository(user.id, repository_id):
            raise HTTPException(status_code=404, detail="Repository not found")
        return Response(status_code=204)

    @app.get("/api/repositories/{repository_id}/pulls")
    def list_pulls(
        repository_id: int,
        user: CurrentUser,
        state: Literal["open", "closed", "all"] = Query(default="all"),
        x_github_token: OptionalGitHubToken = None,
    ) -> list[dict[str, Any]]:
        repo = _owned_repo(service, user, repository_id)
        try:
            pulls = service.list_pull_requests(repo, state=state, token=x_github_token or None)
        except GitHubError as exc:
            raise _github_http_error(exc) from exc
        return [pull.model_dump(mode="json") for pull in pulls]

    @app.post("/api/repositories/{repository_id}/reviews", response_model=ReviewResult, status_code=201)
    def review_pull(
        repository_id: int,
        body: RunReviewRequest,
        user: CurrentUser,
        x_github_token: OptionalGitHubToken = None,
    ) -> ReviewResult:
        repo = _owned_repo(service, user, repository_id)
        mode = _validate_mode(body.mode)
        try:
            return service.review_pull_request(
                user.id,
                repo,
                body.pull_number,
                mode=mode,
                token=x_github_token or None,
                max_steps=min(body.max_steps, min(settings.max_agent_steps, 3)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except GitHubError as exc:
            raise _github_http_error(exc) from exc
        except Exception as exc:  # provider/network errors
            if exc.__class__.__name__ == "ProviderError":
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            raise

    # ------------------------------------------------------------------- demo
    @app.post("/api/demo/reviews", response_model=ReviewResult, status_code=201)
    def demo_review(
        body: DemoReviewRequest, user: CurrentUser
    ) -> ReviewResult:
        if not settings.allow_local_demo:
            raise HTTPException(status_code=403, detail="The bundled demo is disabled on this server")
        mode = _validate_mode(body.mode)
        try:
            return service.demo_review(
                user.id,
                mode=mode,
                max_steps=min(body.max_steps, min(settings.max_agent_steps, 3)),
            )
        except Exception as exc:
            if exc.__class__.__name__ == "ProviderError":
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            raise

    # ---------------------------------------------------------------- reviews
    @app.get("/api/reviews")
    def list_reviews(
        user: CurrentUser,
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        records = service.store.list_reviews(user.id, limit=limit, offset=offset)
        return {
            "total": service.store.count_reviews(user.id),
            "items": [record.model_dump(mode="json") for record in records],
        }

    @app.get("/api/reviews/{review_id}", response_model=ReviewResult)
    def get_review(review_id: str, user: CurrentUser) -> ReviewResult:
        result = service.store.get_review(user.id, review_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Review not found")
        return result

    @app.get("/api/reviews/{review_id}/export")
    def export_review(
        review_id: str,
        user: CurrentUser,
        format: Literal["json", "md"] = Query(default="md"),
    ) -> Response:
        result = service.store.get_review(user.id, review_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Review not found")
        filename = f"repopilot-review-{review_id}"
        if format == "json":
            return Response(
                content=result.model_dump_json(indent=2),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{filename}.json"'},
            )
        return Response(
            content=comments_to_markdown(result),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}.md"'},
        )

    # ------------------------------------------------------------- evaluation
    @app.get("/api/evaluation/latest")
    def evaluation_latest(user: CurrentUser) -> JSONResponse:
        results_path = settings.reports_dir / "benchmark_results.json"
        if not results_path.exists():
            raise HTTPException(
                status_code=404,
                detail=(
                    "No benchmark report found. Run `repopilot benchmark` "
                    "(or `python -m repopilot.cli benchmark`) to generate one."
                ),
            )
        try:
            payload = json.loads(results_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=f"Benchmark report is unreadable: {exc}") from exc
        charts: dict[str, str] = {}
        for name in CHART_FILES:
            if (settings.reports_dir / "charts" / name).exists():
                charts[name] = f"/api/evaluation/charts/{name}"
        return JSONResponse({"results": payload, "charts": charts})

    @app.get("/api/evaluation/charts/{name}", include_in_schema=False)
    def evaluation_chart(name: str, user: CurrentUser) -> FileResponse:
        if name not in CHART_FILES:
            raise HTTPException(status_code=404, detail="Chart not found")
        path = settings.reports_dir / "charts" / name
        if not path.exists():
            raise HTTPException(status_code=404, detail="Chart not found")
        return FileResponse(path, media_type="image/svg+xml")

    return app


def main() -> None:  # pragma: no cover - convenience entry point
    import uvicorn

    uvicorn.run("repopilot.web.app:create_app", factory=True, host="127.0.0.1", port=8000)
