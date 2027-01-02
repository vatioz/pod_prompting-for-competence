from __future__ import annotations

from pathlib import Path
import pytest

from app import config, publisher, storage, worker


def _seed_completed_topic(*, auto_publish: bool = True, both_variants: bool = True) -> dict:
    config.ensure_runtime_dirs()
    topic = storage.create_topic(prompt="Regeneration workflow", overview=True, deep_dive=both_variants)
    research_path = config.GENERATED_RESEARCH_DIR / f"{storage.topic_artifact_stem(topic)}.md"
    research_path.write_text("# Research\nInitial findings.\n", encoding="utf-8")

    variants_to_seed = ["overview", "deep_dive"] if both_variants else ["overview"]
    paths = {}
    for name in variants_to_seed:
        script_path = config.GENERATED_SCRIPTS_DIR / f"{storage.topic_artifact_stem(topic, name)}.md"
        audio_path = config.GENERATED_AUDIO_DIR / storage.topic_audio_filename(topic, name)
        script_path.write_text(f"# Script {name}\nOriginal script.\n", encoding="utf-8")
        audio_path.write_bytes(f"ID3-original-{name}".encode("utf-8"))
        paths[name] = (script_path, audio_path)

    def apply(item: dict) -> None:
        item["research"].update(status="done", path=str(research_path), error=None)
        for name in variants_to_seed:
            script_path, audio_path = paths[name]
            variant = item["variants"][name]
            variant["script_path"] = str(script_path)
            variant["audio_path"] = str(audio_path)
            variant["published_title"] = storage.topic_variant_title(item, name)
            variant["script"].update(status="done", path=str(script_path), model="gpt-test", error=None)
            variant["audio"].update(
                status="done",
                path=str(audio_path),
                provider="elevenlabs",
                voice="voice-1",
                voice_id="voice-1",
                model="tts-1",
                segment_count=1,
                duration_seconds=120,
                error=None,
            )
            if auto_publish:
                variant["status"] = "published"
                variant["published_at"] = "2026-12-01T00:00:00+00:00"
                variant["publish"].update(
                    status="done",
                    public_url=f"https://pod.example.com/audio/{audio_path.name}",
                    completed_at="2026-12-01T00:00:00+00:00",
                    error=None,
                )
            else:
                variant["status"] = "generated"
                variant["publish"].update(status="queued", public_url=None, completed_at=None, error=None)
        item["status"] = "published" if auto_publish else "generated"

    return storage.update_topic(topic["id"], apply)


def test_topic_audio_filename_keeps_initial_name_and_versions_regenerations():
    topic = storage.create_topic(prompt="Audio filename revisions", overview=True, deep_dive=False)
    stem = storage.topic_artifact_stem(topic, "overview")
    assert storage.topic_audio_filename(topic, "overview") == f"{stem}.mp3"

    topic["variants"]["overview"]["audio_revision"] = "bad"
    assert storage.topic_audio_filename(topic, "overview") == f"{stem}.mp3"

    topic["variants"]["overview"]["audio_revision"] = 0
    assert storage.topic_audio_filename(topic, "overview") == f"{stem}.mp3"

    topic["variants"]["overview"]["audio_revision"] = 2
    assert storage.topic_audio_filename(topic, "overview") == f"{stem}-r2.mp3"


def test_regenerate_audio_only_reuses_research_and_script_versions_audio_and_keeps_sibling(monkeypatch):
    topic = _seed_completed_topic(auto_publish=True, both_variants=True)
    sibling_before = topic["variants"]["deep_dive"]

    regenerated = storage.regenerate_variant_stage(topic["id"], "overview", "audio")
    assert regenerated["status"] == "queued"
    assert regenerated["research"]["status"] == "done"
    assert regenerated["variants"]["overview"]["status"] == "queued"
    assert regenerated["variants"]["overview"]["audio_revision"] == 2
    assert regenerated["variants"]["overview"]["script"]["status"] == "done"
    assert regenerated["variants"]["overview"]["audio"]["status"] == "queued"
    assert regenerated["variants"]["overview"]["audio"]["path"] is None
    assert regenerated["variants"]["overview"]["publish"]["status"] == "queued"
    assert regenerated["variants"]["overview"]["published_at"] is None
    assert regenerated["variants"]["deep_dive"] == sibling_before

    calls = []

    def fail_research(**kwargs):
        calls.append("research")
        raise AssertionError("research must not rerun")

    def fail_script(**kwargs):
        calls.append("script")
        raise AssertionError("script must not rerun")

    def fake_tts(*, script_path: Path, output_path: Path, tts_config: dict):
        calls.append(("audio", output_path.name))
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"ID3-regenerated-v2")
        return {
            "provider": "elevenlabs",
            "voice": "voice-2",
            "voice_id": "voice-2",
            "model": "tts-2",
            "segment_count": 2,
            "duration_seconds": 135,
        }

    monkeypatch.setattr(worker, "generate_research_markdown", fail_research)
    monkeypatch.setattr(worker, "generate_script_markdown", fail_script)
    monkeypatch.setattr(worker, "synthesize_script_to_mp3", fake_tts)

    cfg = config.load_config()
    cfg["publishing"]["auto_publish"] = True
    assert worker.DummyWorker(cfg).process_once() is True

    after = storage.get_topic(topic["id"])
    expected_name = f"{storage.topic_artifact_stem(topic, 'overview')}-r2.mp3"
    assert calls == [("audio", expected_name)]
    assert after["status"] == "published"
    assert after["variants"]["overview"]["status"] == "published"
    assert Path(after["variants"]["overview"]["audio"]["path"]).name == expected_name
    assert after["variants"]["overview"]["publish"]["public_url"].endswith(f"/audio/{expected_name}")
    assert after["variants"]["deep_dive"] == sibling_before
    feed_xml = config.GENERATED_FEED_PATH.read_text(encoding="utf-8")
    assert expected_name in feed_xml
    assert Path(sibling_before["audio"]["path"]).name in feed_xml


def test_regenerate_script_with_manual_publish_leaves_variant_generated_and_out_of_feed_until_published(monkeypatch):
    topic = _seed_completed_topic(auto_publish=True, both_variants=True)
    cfg = config.load_config()
    cfg["publishing"]["auto_publish"] = False
    publisher.rebuild_publish_outputs(cfg)

    old_audio_name = Path(topic["variants"]["overview"]["audio"]["path"]).name
    assert old_audio_name in config.GENERATED_FEED_PATH.read_text(encoding="utf-8")

    updated = storage.regenerate_variant_stage(topic["id"], "overview", "script")
    assert updated["variants"]["overview"]["audio_revision"] == 2
    assert updated["variants"]["overview"]["script"]["status"] == "queued"
    assert updated["variants"]["overview"]["audio"]["status"] == "queued"
    assert updated["variants"]["overview"]["publish"]["status"] == "queued"

    calls = []

    def fail_research(**kwargs):
        raise AssertionError("research must not rerun")

    def fake_script(*, topic: dict, variant_name: str, research_markdown: str, output_dir: Path, script_config: dict):
        calls.append(("script", variant_name))
        script_path = output_dir / f"{storage.topic_artifact_stem(topic, variant_name)}.md"
        script_path.write_text("# Updated Script\nFresh take.\n", encoding="utf-8")
        return script_path

    def fake_tts(*, script_path: Path, output_path: Path, tts_config: dict):
        calls.append(("audio", output_path.name))
        output_path.write_bytes(b"ID3-updated-script-v2")
        return {
            "provider": "elevenlabs",
            "voice": "voice-1",
            "voice_id": "voice-1",
            "model": "tts-1",
            "segment_count": 1,
            "duration_seconds": 140,
        }

    monkeypatch.setattr(worker, "generate_research_markdown", fail_research)
    monkeypatch.setattr(worker, "generate_script_markdown", fake_script)
    monkeypatch.setattr(worker, "synthesize_script_to_mp3", fake_tts)

    assert worker.DummyWorker(cfg).process_once() is True

    after = storage.get_topic(topic["id"])
    new_audio_name = f"{storage.topic_artifact_stem(topic, 'overview')}-r2.mp3"
    assert calls == [("script", "overview"), ("audio", new_audio_name)]
    assert after["variants"]["overview"]["status"] == "generated"
    assert after["variants"]["overview"]["publish"]["status"] == "queued"
    assert after["variants"]["deep_dive"]["status"] == "published"
    feed_before_publish = config.GENERATED_FEED_PATH.read_text(encoding="utf-8")
    assert old_audio_name not in feed_before_publish
    assert new_audio_name not in feed_before_publish
    assert Path(after["variants"]["deep_dive"]["audio"]["path"]).name in feed_before_publish

    storage.request_publish(topic["id"], "overview")
    assert worker.DummyWorker(cfg).process_once() is True
    published = storage.get_topic(topic["id"])
    assert published["variants"]["overview"]["status"] == "published"
    assert new_audio_name in config.GENERATED_FEED_PATH.read_text(encoding="utf-8")


def test_regenerate_failed_script_without_prior_audio_keeps_revision_1():
    topic = storage.create_topic(prompt="Failed script", overview=True, deep_dive=False)
    storage.update_topic(
        topic["id"],
        lambda item: (
            item["research"].update(status="done", path="/tmp/research.md"),
            item["variants"]["overview"].update(status="failed"),
            item["variants"]["overview"]["script"].update(status="failed", error="boom"),
        ),
    )

    updated = storage.regenerate_variant_stage(topic["id"], "overview", "script")
    assert updated["variants"]["overview"]["audio_revision"] == 1
    assert updated["variants"]["overview"]["status"] == "queued"
    assert updated["variants"]["overview"]["script"]["status"] == "queued"
    assert updated["variants"]["overview"]["script"]["error"] is None


def test_regenerate_variant_stage_validation_and_missing_topic():
    assert storage.regenerate_variant_stage("missing", "overview", "script") is None

    with pytest.raises(ValueError, match="Unknown variant"):
        storage.regenerate_variant_stage("missing", "summary", "script")

    with pytest.raises(ValueError, match="Unsupported regeneration stage"):
        storage.regenerate_variant_stage("missing", "overview", "research")

    topic = storage.create_topic(prompt="Checks", overview=True, deep_dive=False)
    with pytest.raises(ValueError, match="not enabled"):
        storage.regenerate_variant_stage(topic["id"], "deep_dive", "script")

    with pytest.raises(ValueError, match="queued or processing"):
        storage.regenerate_variant_stage(topic["id"], "overview", "script")

    storage.update_topic(
        topic["id"],
        lambda item: (
            item["research"].update(status="queued", path=None),
            item["variants"]["overview"].update(status="failed"),
        ),
    )
    with pytest.raises(ValueError, match="Research must finish"):
        storage.regenerate_variant_stage(topic["id"], "overview", "script")

    storage.update_topic(
        topic["id"],
        lambda item: (
            item["research"].update(status="done", path="/tmp/r.md"),
            item["variants"]["overview"]["script"].update(status="failed", path=None),
        ),
    )
    with pytest.raises(ValueError, match="Script must finish"):
        storage.regenerate_variant_stage(topic["id"], "overview", "audio")

    storage.unpublish_topic(topic["id"])
    with pytest.raises(ValueError, match="unpublished topic"):
        storage.regenerate_variant_stage(topic["id"], "overview", "script")
