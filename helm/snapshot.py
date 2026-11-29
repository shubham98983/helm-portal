"""Read a frozen Helm SQLite cache without network access or snapshot writes."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from helm.github import GitHubClient, GitHubError


class SnapshotStore:
    def __init__(self, path: str):
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise ValueError("Demo snapshot must be an existing Helm SQLite cache file")
        with self.connect() as db:
            db.execute("SELECT repo,number,payload FROM prs LIMIT 1")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro")
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()


class SnapshotGitHubClient(GitHubClient):
    """Reuse the live client's GET shapes, serving only captured cache responses."""

    def __init__(self, store: SnapshotStore):
        self.store = store
        self.token = ""

    def get(self, path: str, fresh_for: int = 0):
        url = f"{self.base_url}/{path.lstrip('/')}"
        with self.store.connect() as db:
            row = db.execute("SELECT body FROM http_cache WHERE url=?", (url,)).fetchone()
        if row is None:
            raise GitHubError("This GitHub response is not available in the offline snapshot")
        return json.loads(row["body"])
