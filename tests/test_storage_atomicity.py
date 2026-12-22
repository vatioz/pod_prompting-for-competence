from __future__ import annotations

import logging
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
import yaml

from app import storage

REPO_ROOT = Path(__file__).resolve().parents[1]

# Runs in a separate Python process against the same database, like the MCP server will.
WRITER = """
import sys
from app import storage

shared_id, tag, count = sys.argv[1], sys.argv[2], int(sys.argv[3])
for index in range(count):
    storage.create_topic(f"{tag} topic {index}", True, False)
    storage.update_topic(shared_id, lambda topic: topic["research"].setdefault("marks", []).append(tag))
"""


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db_path = tmp_path / "fresh" / "topics.sqlite3"
    topics_path = tmp_path / "fresh" / "topics.yaml"
    monkeypatch.setattr(storage, "DB_PATH", db_path)
    monkeypatch.setattr(storage, "TOPICS_PATH", topics_path)
    return db_path, topics_path


def test_processes_writing_at_once_lose_no_rows_updates_or_episode_numbers():
    shared = storage.create_topic("shared", True, False)
    tags, count = ["a", "b", "c"], 15
    writers = [
        subprocess.Popen([sys.executable, "-c", WRITER, shared["id"], tag, str(count)], cwd=REPO_ROOT, stderr=subprocess.PIPE)
        for tag in tags
    ]
    for writer in writers:
        _, stderr = writer.communicate(timeout=120)
        assert writer.returncode == 0, stderr.decode()

    topics = storage.load_state()["topics"]
    assert len(topics) == 1 + len(tags) * count
    assert sorted(topic["episode_number"] for topic in topics) == list(range(1, len(topics) + 1))
    marks = storage.get_topic(shared["id"])["research"]["marks"]
    assert sorted(marks) == sorted(tag for tag in tags for _ in range(count))


def test_failed_updater_rolls_back_the_whole_change():
    topic = storage.create_topic("rollback", True, False)

    def fail(item):
        item["last_error"] = "half-written"
        raise RuntimeError("updater failed")

    with pytest.raises(RuntimeError, match="updater failed"):
        storage.update_topic(topic["id"], fail)
    assert storage.get_topic(topic["id"]) == topic


def test_init_db_imports_legacy_yaml_once_and_renames_it(fresh_db):
    db_path, topics_path = fresh_db
    topics_path.parent.mkdir(parents=True)
    legacy = [
        {"id": "old-b", "prompt": "Second", "slug": "second", "research": {"path": "/g/research/007_second-old-b.md"},
         "created_at": "2026-06-02T00:00:00+00:00", "variants": {"overview": {"enabled": True, "status": "published"}}},
        {"id": "old-a", "prompt": "First", "slug": "first", "episode_number": 2, "deleted": True,
         "created_at": "2026-06-01T00:00:00+00:00", "user_inputs": {"instructions": "  Keep   it short. "}},
    ]
    topics_path.write_text(yaml.safe_dump({"topics": legacy}), encoding="utf-8")

    storage.init_db()
    storage.init_db()

    assert not topics_path.exists()
    assert topics_path.with_name("topics.yaml.imported").exists()
    topics = storage.load_state()["topics"]
    assert [(t["id"], t["episode_number"], t["deleted"]) for t in topics] == [("old-b", 7, False), ("old-a", 2, True)]
    assert topics[0]["variants"]["overview"]["publish"]["status"] == "done"
    assert topics[1]["user_inputs"]["instructions"] == "Keep it short."
    assert storage.create_topic("next", True, False)["episode_number"] == 8


@pytest.mark.parametrize("contents", ["topics: [\n", "- not a mapping\n", "topics: invalid\n", "topics:\n  - just-a-string\n"])
def test_failed_import_starts_empty_and_keeps_the_yaml(fresh_db, caplog, contents):
    db_path, topics_path = fresh_db
    topics_path.parent.mkdir(parents=True)
    topics_path.write_text(contents, encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger="app.storage"):
        storage.init_db()

    assert "Could not import" in caplog.text
    assert topics_path.read_text(encoding="utf-8") == contents
    assert storage.load_state() == {"topics": []}
    storage.init_db()
    assert topics_path.exists()


def test_empty_or_missing_yaml_creates_an_empty_database(fresh_db):
    db_path, topics_path = fresh_db
    storage.init_db()
    assert storage.load_state() == {"topics": []}

    db_path.unlink()
    for suffix in ("-wal", "-shm"):
        db_path.with_name(db_path.name + suffix).unlink(missing_ok=True)
    topics_path.write_text("", encoding="utf-8")
    storage.init_db()
    assert storage.load_state() == {"topics": []}
    assert topics_path.with_name("topics.yaml.imported").exists()


def test_processes_other_than_the_app_need_an_initialized_database(fresh_db):
    db_path, _ = fresh_db
    with pytest.raises(RuntimeError, match="missing. Start the app first"):
        storage.get_topic("any")
    assert not db_path.exists()

    db_path.parent.mkdir(parents=True)
    sqlite3.connect(db_path).close()
    with pytest.raises(RuntimeError, match="schema version 0, expected 2"):
        storage.list_topics()


def test_init_db_refuses_a_newer_schema(fresh_db):
    db_path, _ = fresh_db
    storage.init_db()
    with sqlite3.connect(db_path) as conn:
        conn.execute(f"PRAGMA user_version = {storage.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="newer than this app"):
        storage.init_db()


def test_database_uses_wal_mode():
    with sqlite3.connect(storage.DB_PATH) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_period_is_validated_and_stored_on_the_topic():
    assert storage.create_topic("no window", True, False)["period"] is None
    assert storage.create_topic("blank window", True, False, period_start=" ", period_end="")["period"] is None
    topic = storage.create_topic("window", True, False, period_start=" 2026-12-09", period_end="2026-12-16 ")
    assert topic["period"] == {"start": "2026-12-09", "end": "2026-12-16"}
    assert storage.get_topic(topic["id"])["period"] == topic["period"]

    for start, end, message in [
        ("2026-12-09", "", "needs both"),
        ("", "2026-12-16", "needs both"),
        ("12/09/2026", "2026-12-16", "YYYY-MM-DD"),
        ("2026-12-16", "2026-12-09", "must not be before"),
    ]:
        with pytest.raises(ValueError, match=message):
            storage.create_topic("bad window", True, False, period_start=start, period_end=end)
    assert len(storage.load_state()["topics"]) == 3


def test_repeating_an_external_ref_returns_the_existing_topic_whatever_its_state():
    first = storage.create_topic("weekly", True, False, external_ref=" weekly-2026-W50 ")
    assert first["external_ref"] == "weekly-2026-W50"
    storage.update_topic(first["id"], lambda topic: topic.update(status="failed", last_error="boom"))

    again = storage.create_topic("weekly, retried", True, True, period_start="2026-12-09", period_end="2026-12-16", external_ref="weekly-2026-W50")

    assert again["id"] == first["id"]
    assert again["status"] == "failed"
    assert again["prompt"] == "weekly"
    assert again["period"] is None

    storage.unpublish_topic(first["id"])
    assert storage.create_topic("weekly", True, False, external_ref="weekly-2026-W50")["id"] == first["id"]
    assert [topic["id"] for topic in storage.load_state()["topics"]] == [first["id"]]


def test_topics_without_an_external_ref_never_collide_and_the_ref_has_a_length_limit():
    topics = [storage.create_topic(f"plain {n}", True, False, external_ref=ref) for n, ref in enumerate(["", "  ", None])]
    assert [topic["external_ref"] for topic in topics] == [None, None, None]
    assert len({topic["id"] for topic in topics}) == 3

    with pytest.raises(ValueError, match="at most 200 characters"):
        storage.create_topic("too long", True, False, external_ref="x" * 201)


def test_unique_index_rejects_a_duplicate_external_ref_below_the_api():
    topic = storage.create_topic("indexed", True, False, external_ref="once")
    duplicate = {**storage._new_topic("other", 99, True, False, {}), "external_ref": "once"}
    with pytest.raises(sqlite3.IntegrityError):
        with storage._write() as conn:
            storage._insert_topic(conn, storage._normalize_topic(duplicate))
    assert [t["id"] for t in storage.load_state()["topics"]] == [topic["id"]]


REF_WRITER = """
import sys
from app import storage

print(storage.create_topic("racing", True, False, external_ref="same-job")["id"])
"""


def test_processes_racing_on_one_external_ref_create_a_single_topic():
    writers = [
        subprocess.Popen([sys.executable, "-c", REF_WRITER], cwd=REPO_ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for _ in range(4)
    ]
    ids = set()
    for writer in writers:
        stdout, stderr = writer.communicate(timeout=120)
        assert writer.returncode == 0, stderr.decode()
        ids.add(stdout.decode().strip())

    topics = storage.load_state()["topics"]
    assert [topic["id"] for topic in topics] == list(ids)


def test_init_db_migrates_a_version_1_database_and_keeps_its_topics(fresh_db):
    db_path, _ = fresh_db
    db_path.parent.mkdir(parents=True)
    with sqlite3.connect(db_path) as conn:
        storage._migration_1_create_topics(conn)
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO topics (id, episode_number, status, deleted, created_at, updated_at, body) "
            "VALUES ('old', 1, 'queued', 0, '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00', "
            "'{\"prompt\": \"Old\", \"slug\": \"old\"}')"
        )
    conn.close()

    storage.init_db()

    old = storage.get_topic("old")
    assert old["prompt"] == "Old"
    assert old["external_ref"] is None
    assert storage.create_topic("new", True, False, external_ref="job-1")["episode_number"] == 2
    assert storage.create_topic("new", True, False, external_ref="job-1")["episode_number"] == 2
