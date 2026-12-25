from __future__ import annotations

import pytest

from repopilot.auth import (
    PBKDF2_ITERATIONS,
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    normalize_email,
    validate_email,
    validate_password,
    verify_password,
)
from repopilot.models import PullRequestDiff, ReviewComment, ReviewResult, ReviewSummary
from repopilot.storage import AppStore, DuplicateUserError

# ---------------------------------------------------------------------------
# Password hashing and input validation
# ---------------------------------------------------------------------------


def test_password_hash_roundtrip_and_random_salt():
    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")

    assert first != second
    algorithm, iterations, salt_hex, digest_hex = first.split("$")
    assert algorithm == "pbkdf2_sha256"
    assert int(iterations) == PBKDF2_ITERATIONS == 210_000
    assert len(bytes.fromhex(salt_hex)) == 16
    assert len(bytes.fromhex(digest_hex)) == 32
    assert "correct horse battery" not in first

    assert verify_password("correct horse battery", first) is True
    assert verify_password("correct horse battery", second) is True
    assert verify_password("wrong password", first) is False
    assert verify_password("", first) is False


def test_verify_password_rejects_malformed_hashes_and_unknown_algorithms():
    for broken in [
        "",
        "plain-text",
        "pbkdf2_sha256$notanint$aa$bb",
        "md5$1$aa$bb",
        "pbkdf2_sha256$1$zz$bb",
        "pbkdf2_sha256$1$aa$zz",
        "pbkdf2_sha256$1$aa",
    ]:
        assert verify_password("anything", broken) is False, broken

    # A hash created with a different iteration count still verifies using
    # the iteration count stored alongside the digest.
    import hashlib

    salt = bytes.fromhex("00" * 16)
    digest = hashlib.pbkdf2_hmac("sha256", b"pw", salt, 1000)
    stored = f"pbkdf2_sha256$1000${salt.hex()}${digest.hex()}"
    assert verify_password("pw", stored) is True
    assert verify_password("nope", stored) is False


def test_email_normalization_and_validation():
    assert normalize_email("  User@Example.COM ") == "user@example.com"
    assert validate_email("  User@Example.COM ") == "user@example.com"
    assert validate_email("first.last+tag@sub.example.co") == "first.last+tag@sub.example.co"

    for bad in ["", "plain", "a@b", "a@b.c", "a b@example.com", "@example.com", "a@", "a@@example.com"]:
        with pytest.raises(ValueError, match="valid email"):
            validate_email(bad)
    with pytest.raises(ValueError, match="valid email"):
        validate_email("a" * 250 + "@example.com")


def test_password_validation_rules():
    assert validate_password("12345678") == "12345678"
    assert validate_password("x" * 256) == "x" * 256

    with pytest.raises(ValueError, match="at least 8"):
        validate_password("short")
    with pytest.raises(ValueError, match="at most 256"):
        validate_password("x" * 257)
    with pytest.raises(ValueError, match="blank"):
        validate_password("        ")
    with pytest.raises(ValueError, match="at least 8"):
        validate_password(None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Signed bearer tokens
# ---------------------------------------------------------------------------


def test_access_token_roundtrip_and_expiry():
    token = create_access_token(7, "user@example.com", secret="s3cret", ttl_seconds=3600)
    assert token.count(".") == 1 and "=" not in token

    payload = decode_access_token(token, secret="s3cret")
    assert payload["sub"] == 7
    assert payload["email"] == "user@example.com"
    assert payload["exp"] - payload["iat"] == 3600

    expired = create_access_token(7, "user@example.com", secret="s3cret", ttl_seconds=-10)
    with pytest.raises(TokenError, match="expired"):
        decode_access_token(expired, secret="s3cret")

    # A zero TTL token is still valid for the remainder of its issue second.
    same_second = create_access_token(7, "user@example.com", secret="s3cret", ttl_seconds=0)
    assert decode_access_token(same_second, secret="s3cret")["sub"] == 7


def test_access_token_rejects_tampering_wrong_secret_and_malformed_input():
    token = create_access_token(1, "user@example.com", secret="s3cret", ttl_seconds=3600)
    encoded, signature = token.split(".", 1)

    with pytest.raises(TokenError, match="signature"):
        decode_access_token(token, secret="different-secret")

    tampered_payload = encoded[:-1] + ("A" if encoded[-1] != "A" else "B")
    with pytest.raises(TokenError, match="signature"):
        decode_access_token(f"{tampered_payload}.{signature}", secret="s3cret")

    tampered_signature = signature[:-1] + ("A" if signature[-1] != "A" else "B")
    with pytest.raises(TokenError):
        decode_access_token(f"{encoded}.{tampered_signature}", secret="s3cret")

    for malformed in ["", "no-dot", "onlyone.", ".onlysig", "a.b.c", "!!!!.!!!!"]:
        with pytest.raises(TokenError):
            decode_access_token(malformed, secret="s3cret")


def test_access_token_rejects_validly_signed_but_wrong_claims():
    import base64
    import hashlib
    import hmac
    import json

    def sign(payload_bytes: bytes, secret: str = "s3cret") -> str:
        encoded = base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
        sig = hmac.new(secret.encode(), encoded.encode("ascii"), hashlib.sha256).digest()
        return f"{encoded}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode('ascii')}"

    future = 4_102_444_800  # year 2100
    with pytest.raises(TokenError, match="Malformed"):
        decode_access_token(sign(b"[1, 2, 3]"), secret="s3cret")
    with pytest.raises(TokenError, match="Malformed"):
        decode_access_token(sign(json.dumps({"exp": future, "sub": "1"}).encode()), secret="s3cret")
    with pytest.raises(TokenError, match="Malformed"):
        decode_access_token(
            sign(json.dumps({"exp": future, "sub": True}).encode()), secret="s3cret"
        )
    with pytest.raises(TokenError, match="expired"):
        decode_access_token(sign(json.dumps({"sub": 1}).encode()), secret="s3cret")
    with pytest.raises(TokenError, match="expired"):
        decode_access_token(sign(json.dumps({"exp": "soon", "sub": 1}).encode()), secret="s3cret")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def make_review(repo: str = "acme/demo", *, comments: int = 1, created_at: str | None = None) -> ReviewResult:
    items = [
        ReviewComment(
            id=f"c{index}",
            file_path="app/mod.py",
            line=index + 1,
            severity="high" if index == 0 else "low",
            category="bug",
            title=f"Issue {index}",
            body="Something is wrong here in this changed line.",
            suggestion="Fix it.",
            evidence=[f"app/mod.py:{index + 1}"],
            confidence=0.8,
            source="llm",
        )
        for index in range(comments)
    ]
    by_severity: dict[str, int] = {}
    for item in items:
        by_severity[item.severity] = by_severity.get(item.severity, 0) + 1
    result = ReviewResult(
        repo_full_name=repo,
        mode="llm_only",
        provider="scripted",
        diff=PullRequestDiff(),
        comments=items,
        summary=ReviewSummary(total_comments=len(items), by_severity=by_severity),
    )
    if created_at is not None:
        result.created_at = created_at
    return result


def test_store_users_duplicates_and_lookup(tmp_path):
    store = AppStore(tmp_path / "nested" / "app.db")
    try:
        user = store.create_user("alice@example.com", "hash-1")
        assert user.id >= 1 and user.email == "alice@example.com" and user.created_at

        with pytest.raises(DuplicateUserError):
            store.create_user("alice@example.com", "hash-2")

        record = store.get_user_by_email("alice@example.com")
        assert record is not None
        assert record.user.id == user.id
        assert record.password_hash == "hash-1"
        assert store.get_user_by_email("missing@example.com") is None
        assert store.get_user(user.id) == user
        assert store.get_user(9999) is None
    finally:
        store.close()


def test_store_repositories_upsert_list_isolation_and_delete(tmp_path):
    store = AppStore(tmp_path / "app.db")
    try:
        alice = store.create_user("alice@example.com", "h")
        bob = store.create_user("bob@example.com", "h")

        def repo_data(url: str, name: str = "demo", **extra):
            return {
                "url": url,
                "owner": "acme",
                "name": name,
                "full_name": f"acme/{name}",
                **extra,
            }

        first = store.save_repository(alice.id, repo_data("https://github.com/acme/demo", description="one"))
        assert first.id >= 1 and first.full_name == "acme/demo"
        assert first.default_branch == "main" and first.private is False and first.source == "github"

        # Connecting the same canonical URL updates the record in place.
        updated = store.save_repository(
            alice.id,
            repo_data(
                "https://github.com/acme/demo",
                default_branch="develop",
                private=True,
                description="updated",
                html_url="https://github.com/acme/demo",
            ),
        )
        assert updated.id == first.id
        assert updated.default_branch == "develop" and updated.private is True
        assert updated.description == "updated" and updated.html_url == "https://github.com/acme/demo"

        second = store.save_repository(alice.id, repo_data("https://github.com/acme/other", "other"))
        bobs = store.save_repository(bob.id, repo_data("https://github.com/acme/demo"))
        assert bobs.id != first.id

        alice_repos = store.list_repositories(alice.id)
        assert {repo.id for repo in alice_repos} == {first.id, second.id}
        assert all(repo.full_name.startswith("acme/") for repo in alice_repos)

        assert store.get_repository(alice.id, first.id) is not None
        assert store.get_repository(bob.id, first.id) is None
        assert store.get_repository(alice.id, 9999) is None

        # Deleting respects ownership.
        assert store.delete_repository(bob.id, first.id) is False
        assert store.get_repository(alice.id, first.id) is not None
        assert store.delete_repository(alice.id, first.id) is True
        assert store.get_repository(alice.id, first.id) is None
        assert store.delete_repository(alice.id, first.id) is False
    finally:
        store.close()


def test_store_reviews_are_scoped_ordered_and_paginated(tmp_path):
    store = AppStore(tmp_path / "app.db")
    try:
        alice = store.create_user("alice@example.com", "h")
        bob = store.create_user("bob@example.com", "h")
        repo = store.save_repository(
            alice.id,
            {"url": "https://github.com/acme/demo", "owner": "acme", "name": "demo", "full_name": "acme/demo"},
        )

        saved = store.save_review(
            alice.id,
            make_review(comments=2, created_at="2024-01-01T00:00:00+00:00"),
            repository_id=repo.id,
        )
        assert saved.review_id is not None and saved.review_id.startswith("rev_")
        assert len(saved.review_id) == len("rev_") + 16
        assert saved.comments == make_review(comments=2).comments

        second = store.save_review(
            alice.id,
            make_review("acme/second", created_at="2024-01-02T00:00:00+00:00"),
            repository_id=repo.id,
        )
        old = store.save_review(alice.id, make_review("acme/old", created_at="2020-01-01T00:00:00+00:00"))
        newest = store.save_review(
            alice.id,
            make_review("acme/new", created_at="2999-01-01T00:00:00+00:00", comments=0),
        )
        bob_review = store.save_review(bob.id, make_review("acme/bob"))

        assert store.count_reviews(alice.id) == 4
        assert store.count_reviews(bob.id) == 1

        records = store.list_reviews(alice.id)
        assert [record.review_id for record in records] == [
            newest.review_id,
            second.review_id,
            saved.review_id,
            old.review_id,
        ]
        assert bob_review.review_id not in {record.review_id for record in records}

        top = records[0]
        assert top.repo_full_name == "acme/new"
        assert top.mode == "llm_only" and top.provider == "scripted"
        assert top.comments_count == 0 and top.high == 0 and top.low == 0

        saved_record = next(record for record in records if record.review_id == saved.review_id)
        assert saved_record.comments_count == 2
        assert saved_record.high == 1 and saved_record.low == 1
        assert saved_record.critical == 0 and saved_record.medium == 0 and saved_record.info == 0
        assert saved_record.latency_ms == 0.0

        page = store.list_reviews(alice.id, limit=2, offset=1)
        assert [record.review_id for record in page] == [second.review_id, saved.review_id]

        # Fetching respects ownership and returns a full ReviewResult.
        loaded = store.get_review(alice.id, saved.review_id or "")
        assert loaded is not None and loaded.review_id == saved.review_id
        assert len(loaded.comments) == 2 and loaded.comments[0].title == "Issue 0"
        assert store.get_review(bob.id, saved.review_id or "") is None
        assert store.get_review(alice.id, "rev_missing") is None

        # Deleting the repository keeps review history but clears the link;
        # deleting the user removes their repositories and reviews.
        assert store.delete_repository(alice.id, repo.id) is True
        assert store.get_review(alice.id, saved.review_id or "") is not None

        with store._lock:  # inspect the foreign-key side effect directly
            row = store._connection.execute(
                "SELECT repository_id FROM reviews WHERE review_id = ?", (saved.review_id,)
            ).fetchone()
            assert row["repository_id"] is None

            store._connection.execute("DELETE FROM users WHERE id = ?", (alice.id,))
            store._connection.commit()
            assert store._connection.execute("SELECT COUNT(*) FROM reviews WHERE user_id = ?", (alice.id,)).fetchone()[0] == 0
            assert store._connection.execute("SELECT COUNT(*) FROM repositories WHERE user_id = ?", (alice.id,)).fetchone()[0] == 0
        assert store.count_reviews(bob.id) == 1
    finally:
        store.close()


def test_store_persists_across_reopen(tmp_path):
    path = tmp_path / "app.db"
    store = AppStore(path)
    user = store.create_user("persist@example.com", "hash")
    stored = store.save_review(user.id, make_review("acme/persist"))
    store.close()

    reopened = AppStore(path)
    try:
        record = reopened.get_user_by_email("persist@example.com")
        assert record is not None and record.user.id == user.id and record.password_hash == "hash"
        loaded = reopened.get_review(user.id, stored.review_id or "")
        assert loaded is not None and loaded.repo_full_name == "acme/persist"
        assert reopened.count_reviews(user.id) == 1
    finally:
        reopened.close()
