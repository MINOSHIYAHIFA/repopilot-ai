"""Bundled demo pull request used when no GitHub repository is configured."""

from __future__ import annotations

from .diff_parser import build_unified_diff, parse_unified_diff
from .models import PullRequestDiff

DEMO_REPO = "repopilot/demo-notes"
DEMO_TITLE = "Add note import, archive and tag helpers"

BASE_FILES: dict[str, str] = {
    "notes/__init__.py": '"""Small note-taking service used by the RepoPilot demo."""\n',
    "notes/storage.py": '''"""JSON-backed note storage."""

import json
from pathlib import Path


class NoteStore:
    def __init__(self, path):
        self.path = Path(path)
        self.notes = self._load()

    def _load(self):
        if not self.path.exists():
            return []
        with self.path.open("r", encoding="utf-8") as fh:
            return json.load(fh)

    def save(self, notes):
        with self.path.open("w", encoding="utf-8") as fh:
            json.dump(notes, fh, indent=2)
        self.notes = notes

    def add_note(self, title, body, pinned=False):
        note = {"id": len(self.notes) + 1, "title": title, "body": body, "pinned": pinned}
        notes = list(self.notes)
        notes.append(note)
        self.save(notes)
        return note

    def delete_note(self, note_id):
        remaining = [note for note in self.notes if note["id"] != note_id]
        changed = len(remaining) != len(self.notes)
        self.save(remaining)
        return changed
''',
    "notes/service.py": '''"""Application services for notes."""

from .storage import NoteStore


def create_note(store: NoteStore, title: str, body: str, *, pinned: bool = False) -> dict:
    """Validate and persist a new note."""
    if not title.strip():
        raise ValueError("title must not be empty")
    return store.add_note(title.strip(), body, pinned=pinned)


def delete_note(store: NoteStore, note_id: int) -> bool:
    """Delete a note by id and report whether anything changed."""
    return store.delete_note(note_id)
''',
    "notes/search.py": '''"""In-memory note search helpers."""


def find_notes(notes, query):
    """Return notes whose title or body contains the query."""
    needle = query.strip().lower()
    if not needle:
        return list(notes)
    return [
        note
        for note in notes
        if needle in note["title"].lower() or needle in note["body"].lower()
    ]


def pinned_notes(notes):
    """Return only pinned notes."""
    return [note for note in notes if note.get("pinned")]
''',
}

HEAD_FILES: dict[str, str] = {
    **BASE_FILES,
    "notes/service.py": BASE_FILES["notes/service.py"]
    + '''

def duplicate_note(store: NoteStore, note_id: int):
    """Copy an existing note into the store."""
    for note in store.notes:
        if note["id"] == note_id:
            return create_note(store, note["title"], note["body"], pinned=False, source="import")
    return None
''',
    "notes/importers.py": '''"""Import and archive helpers for notes."""

import pickle
import subprocess

import requests

API_TOKEN = "np_live_91c2f7a4e8b34d6f7c1e"


def load_backup(path):
    """Load a pickled backup file."""
    with open(path, "rb") as fh:
        return pickle.loads(fh.read())


def fetch_remote_notes(url):
    """Download notes from a remote endpoint."""
    response = requests.get(url)
    return response.json()


def archive_notes(path):
    """Create a compressed archive of the notes directory."""
    subprocess.run(f"tar -czf notes.tgz {path}", shell=True, check=True)


def import_notes(store, rows):
    """Import notes from dictionaries."""
    imported = []
    for row in rows:
        imported.append(create_note(store, row["title"], row["body"], pinned=row.get("pinned", False)))
    return imported
''',
    "notes/db.py": '''"""Experimental SQLite search backend."""

import sqlite3


def search_notes(connection: sqlite3.Connection, term: str):
    """Search notes by title."""
    query = f"SELECT id, title FROM notes WHERE title LIKE '%{term}%'"
    return connection.execute(query).fetchall()
''',
    "notes/validation.py": '''"""Tag normalisation helpers."""


def normalize_tags(tags, defaults=[]):
    """Return cleaned, lower-case tags."""
    try:
        return [tag.strip().lower() for tag in (tags or defaults)]
    except:
        return defaults
''',
}


def build_demo_case() -> dict:
    """Return base/head snapshots and a parsed diff for the bundled PR."""

    diff_text = build_unified_diff(BASE_FILES, HEAD_FILES)
    diff: PullRequestDiff = parse_unified_diff(diff_text)
    return {
        "repo_full_name": DEMO_REPO,
        "title": DEMO_TITLE,
        "description": (
            "Demo pull request with intentionally unsafe and buggy code. "
            "It exercises RAG, static analysis, the agent loop and validation without GitHub."
        ),
        "base_files": BASE_FILES,
        "head_files": HEAD_FILES,
        "diff_text": diff_text,
        "diff": diff,
    }
