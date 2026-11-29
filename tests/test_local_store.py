from concurrent.futures import ThreadPoolExecutor

from helm.store import Store


def test_schema_append_only_persistence_and_tie_order(tmp_path, monkeypatch):
    store = Store(str(tmp_path))
    monkeypatch.setattr("helm.store.time.time", lambda: 100)
    first = store.add_signoff("org/repo", 1, "violation", "bootstrap", "Reviewed exception", "lead")
    second = store.add_signoff("org/repo", 1, "unknown", "emergency", "Another exception", "lead")
    note = store.add_note("org/repo", 1, "reviewer", "<script>text only</script>")
    store.add_note("org/other", 1, "lead", "Separate")
    reopened = Store(str(tmp_path))
    assert reopened.signoffs("org/repo", 1) == [first, second]
    assert first["id"] < second["id"] and first["created_at"] == second["created_at"]
    assert reopened.notes("org/repo", 1) == [note]
    assert reopened.note_count("org/repo", 1) == 1
    assert reopened.signoffs("org/repo", 99) == []
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM prs").fetchone()[0] == 0


def test_local_store_and_rate_limit_separation(tmp_path):
    live = Store(str(tmp_path))
    demo = Store(str(tmp_path), filename="demo-local.db")
    live.add_note("org/repo", 1, "lead", "Live only")
    demo.add_note("org/repo", 1, "lead", "Demo only")
    assert live.notes("org/repo", 1)[0]["body"] == "Live only"
    assert demo.notes("org/repo", 1)[0]["body"] == "Demo only"
    assert all(live.allow_local_write("lead", now=100) for _ in range(30))
    assert not Store(str(tmp_path)).allow_local_write("LEAD", now=159)
    assert live.allow_local_write("reviewer", now=159)
    assert live.allow_local_write("lead", now=160)
    assert demo.allow_local_write("lead", now=159)


def test_rate_limit_is_atomic(tmp_path):
    stores = [Store(str(tmp_path)) for _ in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        allowed = list(pool.map(lambda n: stores[n % 8].allow_local_write("lead", now=100), range(60)))
    assert sum(allowed) == 30
