import asyncio
import csv
import io
import json
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from helm.auth import hash_password
from helm.github import GitHubClient
from helm.main import create_app
from helm.store import Store

ROLES = (None, "viewer", "member", "reviewer", "lead")


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    monkeypatch.delenv("HELM_DEMO_SNAPSHOT", raising=False)
    monkeypatch.delenv("HELM_ALLOW_ANONYMOUS", raising=False)
    monkeypatch.delenv("COPILOT_URL", raising=False)
    config = tmp_path / "config"
    config.mkdir()
    lines = []
    encoded = hash_password("test password")
    for role in ROLES[1:]:
        parent = "" if role == "lead" else "lead"
        lines.append(
            f'[[member]]\ngithub="{role}"\nname="{role}"\nrole="{role}"\ntitle="Test"\n'
            f'reports_to="{parent}"\npassword_hash="{encoded}"\n'
        )
    (config / "team.toml").write_text("\n".join(lines))
    (config / "project.toml").write_text(
        'name="Helm"\ntagline="Tag"\npurpose="Test"\nphase="Test"\ntech_stack=[]\n'
        '[[repo]]\nfull_name="org/repo"\n[[repo]]\nfull_name="org/second"\n'
    )
    store = Store(str(tmp_path / "data"))
    now = datetime.now(timezone.utc)
    with store.connect() as db:
        for number, repo, author, age, closed in [
            (10, "org/repo", "dev", 48, False),
            (12, "org/repo", "dev", 72, False),
            (13, "org/repo", "MeMbEr", 90, False),
            (14, "org/repo", "dev", 96, False),
            (11, "org/repo", "dev", 24, True),
            (16, "org/repo", "dev", 24, True),
            (17, "org/repo", "dev", 24, True),
            (20, "org/second", "dev", 30, False),
            (21, "other/repo", "dev", 120, False),
        ]:
            pull = {
                "number": number,
                "state": "closed" if closed else "open",
                "draft": False,
                "title": f"Change {number}",
                "user": {"login": author},
                "created_at": (now - timedelta(hours=age)).isoformat(),
                "updated_at": now.isoformat(),
                "merged_at": (now - timedelta(hours=1)).isoformat() if closed else None,
                "closed_at": now.isoformat() if closed else None,
                "head": {"sha": f"sha-{number}", "ref": "ai/fix" if number == 12 else "fix"},
                "base": {"ref": "unknown" if number == 17 else "main"},
                "labels": [{"name": "ai-generated"}] if closed else [],
                "html_url": f"https://github.com/{repo}/pull/{number}",
            }
            commits = (
                [
                    {
                        "commit": {
                            "committer": {"date": (now - timedelta(hours=6)).isoformat()},
                            "message": "Fix\nAI-Assisted: Codex",
                        }
                    }
                ]
                if number == 12
                else []
            )
            db.execute(
                "INSERT INTO prs(repo,number,payload,commits_payload,updated_at) VALUES (?,?,?,?,?)",
                (repo, number, json.dumps(pull), json.dumps(commits), now.isoformat()),
            )
            check = {
                "name": "CI",
                "head_sha": f"sha-{number}",
                "status": "completed",
                "conclusion": "success",
            }
            db.execute(
                "INSERT INTO checks VALUES (?,?,?,?,?)",
                (repo, number, str(number), f"sha-{number}", json.dumps(check)),
            )
        for repo in ("org/repo", "org/second", "other/repo"):
            db.execute("INSERT INTO repo_approvers VALUES (?,?,?,?)", (repo, "main", "member\nreviewer", 1))
        db.execute("INSERT INTO repo_approvers VALUES (?,?,?,?)", ("org/repo", "unknown", "__ERROR__", 1))
        for number, user, sha in [
            (12, "MeMbEr", "old"),
            (13, "member", "old"),
            (14, "member", "sha-14"),
            (16, "member", "sha-16"),
            (16, "reviewer", "sha-16"),
        ]:
            review = {
                "user": {"login": user},
                "state": "APPROVED",
                "commit_id": sha,
                "submitted_at": (now - timedelta(hours=2)).isoformat(),
            }
            db.execute("INSERT INTO reviews VALUES (?,?,?,?)", ("org/repo", number, user, json.dumps(review)))
        for role in ROLES[1:]:
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (f"session-{role}", role, time.time() + 3600))

    def no_network(request):
        assert request.method == "GET"
        raise AssertionError("Workflow endpoints must use cached GitHub data")

    app = create_app(config, store, GitHubClient(store, token="", transport=httpx.MockTransport(no_network)))
    return app, store, config


def client_for(app, role):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://helm.test",
        cookies={"helm_session": f"session-{role}"} if role else {},
    )


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize(
    "path,writers",
    [
        ("/api/me/reviews", None),
        ("/api/prs/org/repo/10/notes", None),
        ("/api/prs/org/repo/10/notes", {"lead", "reviewer"}),
        ("/api/audit/org/repo/11/signoff", {"lead"}),
        ("/api/audit", {"lead", "reviewer"}),
        ("/api/audit.csv", {"lead", "reviewer"}),
    ],
)
def test_role_matrix(workflow, role, path, writers):
    app, _, _ = workflow

    async def exercise():
        async with client_for(app, role) as client:
            if path.endswith("signoff"):
                r = await client.post(path, json={"category": "bootstrap", "reason": "Reviewed exception"})
            elif path.endswith("notes") and writers:
                r = await client.post(path, json={"body": "Local note"})
            else:
                r = await client.get(path)
            expected = (
                401
                if role is None
                else 403
                if writers and role not in writers
                else (201 if r.request.method == "POST" else 200)
            )
            assert r.status_code == expected

    asyncio.run(exercise())


def test_my_reviews_and_home_count(workflow):
    app, _, _ = workflow

    async def exercise():
        async with client_for(app, "member") as client:
            items = (await client.get("/api/me/reviews")).json()["items"]
            assert [(p["repo"], p["number"]) for p in items] == [
                ("org/repo", 10),
                ("org/second", 20),
                ("org/repo", 12),
            ]
            assert items[0]["age_hours"] == pytest.approx(48, abs=0.1)
            assert items[0]["reason"] == "not reviewed yet"
            stale = items[-1]
            assert stale["age_hours"] == pytest.approx(6, abs=0.1)
            assert stale["reason"] == "your approval is stale after a new commit"
            assert stale["ai_reasons"] == ["branch", "commit trailer"]
            assert stale["is_ai"] and stale["gate_status"] == "awaiting"
            assert stale["checks"]["overall"] == "passing"
            assert stale["other_reviewers"] == ["reviewer"]
            assert (await client.get("/api/overview")).json()["waiting_for_you"] == 3
        async with client_for(app, "viewer") as client:
            assert (await client.get("/api/me/reviews")).json()["items"] == []
        app.state.anonymous = True
        async with client_for(app, None) as client:
            for path in ("/api/me/reviews", "/api/prs/org/repo/10/notes"):
                assert (await client.get(path)).status_code == 401
            assert (await client.post("/api/prs/org/repo/10/notes", json={"body": "No"})).status_code == 401

    asyncio.run(exercise())


def test_signoff_history_verdict_unchanged_csv_and_409(workflow):
    app, store, _ = workflow
    reason = '=HYPERLINK("https://example.test")'

    async def exercise():
        async with client_for(app, "lead") as client:
            for number in (10, 16):
                assert (
                    await client.post(
                        f"/api/audit/org/repo/{number}/signoff",
                        json={"category": "bootstrap", "reason": "A reviewed exception"},
                    )
                ).status_code == 409
            before = next(x for x in (await client.get("/api/audit")).json()["entries"] if x["number"] == 11)
            for category, text in [("bootstrap", "Initial annotation"), ("accepted_risk", reason)]:
                assert (
                    await client.post(
                        "/api/audit/org/repo/11/signoff", json={"category": category, "reason": text}
                    )
                ).status_code == 201
            after = next(x for x in (await client.get("/api/audit")).json()["entries"] if x["number"] == 11)
            assert after["verdict"] == before["verdict"] == "violation"
            assert after["reasons"] == before["reasons"]
            assert [s["category"] for s in after["signoff_history"]] == ["bootstrap", "accepted_risk"]
            assert all(s["verdict_at_signoff"] == "violation" for s in after["signoff_history"])
            assert after["signoff"]["signed_by"] == "lead"
            assert (
                await client.post(
                    "/api/audit/org/repo/17/signoff",
                    json={"category": "false_positive", "reason": "Unknown policy reviewed"},
                )
            ).status_code == 201
            unknown = next(x for x in (await client.get("/api/audit")).json()["entries"] if x["number"] == 17)
            assert unknown["verdict"] == "unknown"
            rows = list(csv.DictReader(io.StringIO((await client.get("/api/audit.csv")).text)))
            row = next(x for x in rows if x["number"] == "11")
            assert row["signoff_reason"] == "'" + reason
            assert row["signoff_category"] == "accepted_risk" and row["signoff_by"] == "lead"
            assert row["signoff_at"] == after["signoff"]["created_at"]
            for method in (client.put, client.patch, client.delete):
                assert (await method("/api/audit/org/repo/11/signoff")).status_code == 405
            assert len(store.signoffs("org/repo", 11)) == 2

    asyncio.run(exercise())


def test_notes_history_count_and_append_only(workflow):
    app, _, _ = workflow

    async def exercise():
        for role, text in [("reviewer", "<img src=x onerror=alert(1)>"), ("lead", "Second note")]:
            async with client_for(app, role) as client:
                assert (
                    await client.post("/api/prs/org/repo/10/notes", json={"body": text})
                ).status_code == 201
        async with client_for(app, "viewer") as client:
            notes = (await client.get("/api/prs/org/repo/10/notes")).json()["notes"]
            assert [n["author"] for n in notes] == ["reviewer", "lead"]
            assert notes[0]["body"] == "<img src=x onerror=alert(1)>" and notes[0]["id"] < notes[1]["id"]
            cards = (await client.get("/api/prs/board")).json()["columns"]
            assert next(p for col in cards.values() for p in col if p["number"] == 10)["note_count"] == 2
        async with client_for(app, "lead") as client:
            for method in (client.put, client.patch, client.delete):
                assert (await method("/api/prs/org/repo/10/notes")).status_code == 405
            assert len((await client.get("/api/prs/org/repo/10/notes")).json()["notes"]) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/prs/org/repo/10/notes", {"body": ""}),
        ("/api/prs/org/repo/10/notes", {"body": "x" * 501}),
        ("/api/prs/org/repo/10/notes", {"body": 123}),
        ("/api/prs/org/repo/10/notes", {"body": None}),
        ("/api/audit/org/repo/11/signoff", {"category": "bootstrap", "reason": "x" * 9}),
        ("/api/audit/org/repo/11/signoff", {"category": "bootstrap", "reason": "x" * 501}),
        ("/api/audit/org/repo/11/signoff", {"category": "bootstrap", "reason": 1234567890}),
        ("/api/audit/org/repo/11/signoff", {"category": "invalid", "reason": "Valid length reason"}),
    ],
)
def test_invalid_lengths_and_types(workflow, path, payload):
    app, _, _ = workflow

    async def exercise():
        async with client_for(app, "lead") as client:
            assert (await client.post(path, json=payload)).status_code == 422

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/api/prs/org/repo/10/notes", {"body": "x"}),
        ("/api/prs/org/repo/10/notes", {"body": "x" * 500}),
        ("/api/audit/org/repo/11/signoff", {"category": "emergency", "reason": "x" * 10}),
        ("/api/audit/org/repo/11/signoff", {"category": "accepted_risk", "reason": "x" * 500}),
    ],
)
def test_valid_length_boundaries_and_json_required(workflow, path, payload):
    app, _, _ = workflow

    async def exercise():
        async with client_for(app, "lead") as client:
            assert (
                await client.post(path, content="invalid", headers={"Content-Type": "text/plain"})
            ).status_code == 415
            assert (
                await client.post(path, content="{}", headers={"Content-Type": "application/json-bogus"})
            ).status_code == 415
            assert (await client.post(path, json=payload)).status_code == 201

    asyncio.run(exercise())


def test_shared_per_user_rate_limit_and_missing_pr(workflow):
    app, store, _ = workflow

    async def exercise():
        async with client_for(app, "lead") as client:
            for path in ("/api/prs/missing/repo/10/notes", "/api/prs/org/repo/999/notes"):
                assert (await client.get(path)).status_code == 404
                assert (await client.post(path, json={"body": "No"})).status_code == 404
            assert (
                await client.post(
                    "/api/audit/org/repo/999/signoff",
                    json={"category": "bootstrap", "reason": "Not a real PR"},
                )
            ).status_code == 404
            for i in range(30):
                if i % 2:
                    r = await client.post(
                        "/api/audit/org/repo/11/signoff",
                        json={"category": "bootstrap", "reason": "Reviewed exception"},
                    )
                else:
                    r = await client.post("/api/prs/org/repo/10/notes", json={"body": "Note"})
                assert r.status_code == 201
            r = await client.post("/api/prs/org/repo/10/notes", json={"body": "Limited"})
            assert r.status_code == 429 and r.headers["Retry-After"] == "60"
        async with client_for(app, "reviewer") as client:
            assert (
                await client.post("/api/prs/org/repo/10/notes", json={"body": "Other user"})
            ).status_code == 201
        assert len(store.notes("org/repo", 10)) == 16
        assert len(store.signoffs("org/repo", 11)) == 15

    asyncio.run(exercise())


def test_csv_escapes_every_new_cell(workflow):
    app, store, _ = workflow
    store.add_signoff("org/repo", 11, "violation", "=category", "+reason with,comma\nand newline", "@actor")
    with store.connect() as db:
        db.execute("UPDATE audit_signoffs SET created_at=?", ("-date",))

    async def exercise():
        async with client_for(app, "lead") as client:
            rows = list(csv.DictReader(io.StringIO((await client.get("/api/audit.csv")).text)))
            row = next(r for r in rows if r["number"] == "11")
            assert row["signoff_category"] == "'=category"
            assert row["signoff_reason"] == "'+reason with,comma\nand newline"
            assert row["signoff_by"] == "'@actor"
            assert row["signoff_at"] == "'-date"

    asyncio.run(exercise())


@pytest.mark.parametrize("path", ["/api/prs/org/repo/10/notes", "/api/audit/org/repo/11/signoff"])
def test_write_permissions_checked_before_invalid_body_and_errors_have_csp(workflow, path):
    app, _, _ = workflow

    async def exercise():
        async with client_for(app, "viewer") as client:
            response = await client.post(
                path, content="malformed", headers={"Content-Type": "application/json"}
            )
            assert response.status_code == 403
            assert "Content-Security-Policy" in response.headers
        app.state.anonymous = True
        async with client_for(app, None) as client:
            assert (await client.post(path, json={})).status_code == 401

    asyncio.run(exercise())
