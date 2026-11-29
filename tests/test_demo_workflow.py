import asyncio
import hashlib
import json
import os
import time

import httpx
import pytest
from test_workflow_api import workflow  # noqa: F401

from helm.main import create_app
from helm.store import Store


def test_demo_snapshot_and_local_annotations_are_isolated(workflow, monkeypatch):  # noqa: F811
    _, live, config = workflow
    snapshot = Store(str(live.data_dir.parent / "snapshot"))
    with live.connect() as source, snapshot.connect() as target:
        for table in ("prs", "reviews", "checks", "repo_approvers"):
            for row in source.execute(f"SELECT * FROM {table}"):
                target.execute(f"INSERT INTO {table} VALUES ({','.join('?' for _ in row)})", tuple(row))
        for repo in ("org/repo", "org/second"):
            for suffix, body in [
                ("", {"default_branch": "main"}),
                ("/actions/runs?per_page=100", {"workflow_runs": []}),
                ("/issues?state=all&sort=updated&direction=desc&per_page=100", []),
            ]:
                target.execute(
                    "INSERT INTO http_cache VALUES (?,?,?,?)",
                    (f"https://api.github.com/repos/{repo}{suffix}", None, json.dumps(body), 1),
                )
    before = hashlib.sha256(snapshot.path.read_bytes()).digest()
    live.add_note("org/repo", 10, "lead", "Live only")
    monkeypatch.setenv("HELM_DEMO_SNAPSHOT", str(snapshot.path))
    monkeypatch.setenv("COPILOT_URL", "http://copilot.invalid")

    def no_network(*args, **kwargs):
        raise AssertionError("Demo must never use the network")

    monkeypatch.setattr(httpx.Client, "send", no_network)
    monkeypatch.setattr(httpx, "get", no_network)
    app = create_app(config, live)
    assert app.state.store.path == live.data_dir / "demo-local.db"
    with app.state.store.connect() as db:
        db.execute("INSERT INTO sessions VALUES (?,?,?)", ("demo", "lead", time.time() + 3600))

    async def exercise():
        async with app.router.lifespan_context(app):
            assert not app.state.sync_service._thread
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://helm.test",
                cookies={"helm_session": "demo"},
            ) as client:
                status = (await client.get("/api/status")).json()
                assert status["demo"]
                assert any("snapshot" in n.lower() and "demo-local.db" in n for n in status["notices"])
                project = (await client.get("/api/project")).json()
                assert all(repo["metadata"]["default_branch"] == "main" for repo in project["repos"])
                for path in (
                    "/api/project",
                    "/api/overview",
                    "/api/work/issues",
                    "/api/activity",
                    "/api/prs/board",
                    "/api/me/reviews",
                ):
                    assert (await client.get(path)).status_code == 200
                assert (await client.get("/api/prs/org/repo/10/notes")).json()["notes"] == []
                assert (
                    await client.post("/api/prs/org/repo/10/notes", json={"body": "Demo only"})
                ).status_code == 201
                assert (
                    await client.post(
                        "/api/audit/org/repo/11/signoff",
                        json={"category": "bootstrap", "reason": "Offline local annotation"},
                    )
                ).status_code == 201
                signed = next(
                    x for x in (await client.get("/api/audit")).json()["entries"] if x["number"] == 11
                )
                assert (
                    signed["verdict"] == "violation"
                    and signed["signoff"]["reason"] == "Offline local annotation"
                )
                assert (await client.post("/api/sync", json={"repo": "org/repo"})).status_code == 409

    asyncio.run(exercise())
    assert hashlib.sha256(snapshot.path.read_bytes()).digest() == before
    assert [n["body"] for n in live.notes("org/repo", 10)] == ["Live only"]
    assert live.signoffs("org/repo", 11) == []
    reopened = create_app(config, live)
    assert reopened.state.local_store.notes("org/repo", 10)[0]["body"] == "Demo only"
    monkeypatch.delenv("HELM_DEMO_SNAPSHOT")
    live_app = create_app(config, live)
    assert live_app.state.local_store.path == live.path
    assert live_app.state.local_store.signoffs("org/repo", 11) == []


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_demo_rejects_snapshot_alias_of_local_write_database(tmp_path, monkeypatch, alias):
    source = Store(str(tmp_path), filename="demo-local.db")
    snapshot = source.path
    if alias != "direct":
        snapshot = tmp_path / "snapshot.db"
        if alias == "symlink":
            snapshot.symlink_to(source.path)
        else:
            os.link(source.path, snapshot)
    before = source.path.read_bytes()
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HELM_DEMO_SNAPSHOT", str(snapshot))
    with pytest.raises(ValueError, match="separate"):
        create_app(tmp_path)
    assert source.path.read_bytes() == before
