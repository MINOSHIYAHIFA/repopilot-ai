from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

TRUE_VALUES = {"1", "true", "yes", "on"}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in TRUE_VALUES


def default_reports_dir() -> Path:
    """Reports directory: explicit env override, source checkout, or cwd.

    Installed packages (for example inside a container) do not ship the
    repository layout next to the module, so they fall back to ``./reports``.
    """

    configured = os.getenv("REPOPILOT_REPORTS_DIR")
    if configured:
        return Path(configured)
    if (PROJECT_ROOT / "benchmarks").is_dir():
        return PROJECT_ROOT / "reports"
    return Path.cwd() / "reports"


def default_dataset_path() -> Path:
    """Default benchmark dataset bundled with the source tree or working dir."""

    configured = os.getenv("REPOPILOT_DATASET")
    if configured:
        return Path(configured)
    for candidate in (
        PROJECT_ROOT / "benchmarks" / "dataset.json",
        Path.cwd() / "benchmarks" / "dataset.json",
    ):
        if candidate.is_file():
            return candidate
    return PROJECT_ROOT / "benchmarks" / "dataset.json"


@dataclass
class Settings:
    """Runtime configuration, populated from environment variables.

    The zero-configuration defaults are deliberately offline-friendly:
    deterministic hashing embeddings, a SQLite vector store and the
    rule-based offline reviewer. Configure an LLM provider for real reviews.
    """

    data_dir: Path = field(default_factory=lambda: Path(os.getenv("REPOPILOT_DATA_DIR", "data")))
    reports_dir: Path = field(default_factory=default_reports_dir)
    auth_secret: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_AUTH_SECRET", "dev-only-change-this-secret")
    )
    token_ttl_seconds: int = field(
        default_factory=lambda: int(os.getenv("REPOPILOT_TOKEN_TTL_SECONDS", str(7 * 24 * 3600)))
    )

    llm_provider: str = field(default_factory=lambda: os.getenv("REPOPILOT_LLM_PROVIDER", "offline").lower())
    llm_model: str = field(default_factory=lambda: os.getenv("REPOPILOT_LLM_MODEL", "qwen2.5-coder:7b"))
    llm_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("REPOPILOT_LLM_TIMEOUT_SECONDS", "120"))
    )
    ollama_base_url: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_OLLAMA_BASE_URL", "http://localhost:11434")
    )
    openai_base_url: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_OPENAI_BASE_URL", "https://api.openai.com/v1")
    )
    openai_api_key: str = field(default_factory=lambda: os.getenv("REPOPILOT_OPENAI_API_KEY", ""))

    embedding_backend: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_EMBEDDING_BACKEND", "hashing").lower()
    )
    embedding_model: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    )
    embedding_dimension: int = field(
        default_factory=lambda: int(os.getenv("REPOPILOT_EMBEDDING_DIMENSION", "384"))
    )
    vector_backend: str = field(default_factory=lambda: os.getenv("REPOPILOT_VECTOR_BACKEND", "sqlite").lower())

    github_token: str = field(default_factory=lambda: os.getenv("REPOPILOT_GITHUB_TOKEN", "") or os.getenv("GITHUB_TOKEN", ""))
    github_api_url: str = field(
        default_factory=lambda: os.getenv("REPOPILOT_GITHUB_API_URL", "https://api.github.com")
    )
    github_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("REPOPILOT_GITHUB_TIMEOUT_SECONDS", "30"))
    )

    max_agent_steps: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_MAX_AGENT_STEPS", "3")))
    rag_top_k: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_RAG_TOP_K", "4")))
    rag_followup_top_k: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_RAG_FOLLOWUP_TOP_K", "3")))
    max_changed_files: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_MAX_CHANGED_FILES", "50")))
    max_repo_files: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_MAX_REPO_FILES", "1500")))
    max_file_bytes: int = field(default_factory=lambda: int(os.getenv("REPOPILOT_MAX_FILE_BYTES", "512000")))
    allow_local_demo: bool = field(default_factory=lambda: _env_bool("REPOPILOT_ALLOW_DEMO", True))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "repopilot.db"

    @property
    def vector_path(self) -> Path:
        return self.data_dir / "vectors"

    @classmethod
    def from_env(cls) -> "Settings":
        return cls()

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.vector_path.mkdir(parents=True, exist_ok=True)


def generate_secret() -> str:
    """Utility used by deployment docs/tests to create a strong auth secret."""

    return secrets.token_urlsafe(48)
