from __future__ import annotations

from mornye.core import db
from mornye.core.connect.link_sync import LinkSyncStore


def test_sync_identity_and_pages_skip_the_requesting_author():
    store = LinkSyncStore()
    identity = store.identity()
    assert len(identity) == 32

    store.record("loved", "track-a", {"track": {"title": "A"}})
    store.record("loved", "track-b", {"track": {"title": "B"}})

    page = store.page(device="phone", limit=1)
    assert page["device"] == identity
    assert page["cursor"] == 1
    assert page["latest"] == 2
    assert page["more"] is True
    assert [change["key"] for change in page["changes"]] == ["track-a"]

    own = store.page(device=identity)
    assert own["changes"] == []
    assert own["cursor"] == own["latest"] == 2


def test_sync_coalesces_by_key_and_keeps_tombstones():
    store = LinkSyncStore()
    store.record("loved", "track-a", {"title": "A"}, updated_ms=10)
    store.record("loved", "track-a", None, deleted=True, updated_ms=20)

    page = store.page(device="other")
    assert page["latest"] == 2
    assert len(page["changes"]) == 1
    assert page["changes"][0]["deleted"] is True
    assert page["changes"][0]["updatedMs"] == 20
    assert "data" not in page["changes"][0]


def test_incoming_conflicts_use_timestamp_then_origin():
    store = LinkSyncStore()
    applied: list[dict] = []

    def mutate(change):
        applied.append(change)

    assert (
        store.apply(
            [
                {
                    "kind": "loved",
                    "key": "track-a",
                    "updatedMs": 5,
                    "origin": "b",
                    "data": {"n": 1},
                }
            ],
            mutate,
        )
        == 1
    )
    assert (
        store.apply(
            [
                {
                    "kind": "loved",
                    "key": "track-a",
                    "updatedMs": 5,
                    "origin": "a",
                    "data": {"n": 2},
                }
            ],
            mutate,
        )
        == 0
    )
    assert (
        store.apply(
            [
                {
                    "kind": "loved",
                    "key": "track-a",
                    "updatedMs": 5,
                    "origin": "c",
                    "data": {"n": 3},
                }
            ],
            mutate,
        )
        == 1
    )
    assert [item["origin"] for item in applied] == ["b", "c"]
    assert store.page(device="phone")["changes"][0]["origin"] == "c"


def test_sync_page_reports_reset_when_since_is_ahead():
    page = LinkSyncStore().page(since=999, device="phone")
    assert page["cursor"] == page["latest"] == 0
    assert page["more"] is False
    assert page["changes"] == []


def test_generic_sql_triggers_record_insert_update_and_delete():
    conn = db.connection()
    with conn:
        conn.execute("CREATE TABLE sync_fixture (id TEXT PRIMARY KEY, label TEXT)")
    store = LinkSyncStore()
    store.install_triggers(
        table="sync_fixture",
        kind="loved",
        key_column="id",
        data_columns=("label",),
    )
    with conn:
        conn.execute("INSERT INTO sync_fixture VALUES ('x', 'first')")
        conn.execute("UPDATE sync_fixture SET label='second' WHERE id='x'")
    update = store.page(device="peer")["changes"][0]
    assert update["data"] == {"label": "second"}
    with conn:
        conn.execute("DELETE FROM sync_fixture WHERE id='x'")
    delete = store.page(device="peer")["changes"][0]
    assert delete["deleted"] is True


def test_generic_sql_triggers_separate_owner_scopes():
    conn = db.connection()
    with conn:
        conn.execute(
            "CREATE TABLE sync_owner_fixture (owner TEXT, id TEXT, label TEXT, "
            "PRIMARY KEY(owner, id))"
        )
    store = LinkSyncStore()
    store.install_triggers(
        table="sync_owner_fixture",
        kind="wishlist",
        key_column="id",
        data_columns=("label",),
        owner_column="owner",
    )
    with conn:
        conn.execute("INSERT INTO sync_owner_fixture VALUES ('alice', 'same', 'A')")
        conn.execute("INSERT INTO sync_owner_fixture VALUES ('bob', 'same', 'B')")
    assert store.page(owner="alice", device="peer")["changes"][0]["data"] == {
        "label": "A"
    }
    assert store.page(owner="bob", device="peer")["changes"][0]["data"] == {
        "label": "B"
    }
