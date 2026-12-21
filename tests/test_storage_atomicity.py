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
    with pytest.raises(RuntimeError, match="schema version 0, expected 1"):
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
