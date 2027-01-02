from __future__ import annotations

import pytest

from app import app as app_module, artifacts, config, storage, worker


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(worker.DummyWorker, "start", lambda self: None)
    flask_app = app_module.create_app()
    flask_app.config["TESTING"] = True
    yield flask_app, flask_app.test_client()
    flask_app.config["WORKER"].stop()


def _seed_topic_with_artifacts(
    *,
    prompt: str = "Artifact review topic",
    framing: str = "software_engineering",
    status: str = "published",
    external_ref: str = "",
    deep_dive: bool = False,
) -> dict:
    config.ensure_runtime_dirs()
    topic = storage.create_topic(
        prompt=prompt,
        overview=True,
        deep_dive=deep_dive,
        instructions="Focus on trade-offs.",
        framing=framing,
        period_start="2026-12-01",
        period_end="2026-12-14",
        external_ref=external_ref,
    )
    research_path = config.GENERATED_RESEARCH_DIR / f"{storage.topic_artifact_stem(topic)}.md"
    research_path.write_text("# Research Notes\nKey verified facts.\n", encoding="utf-8")

    overview_script = config.GENERATED_SCRIPTS_DIR / f"{storage.topic_artifact_stem(topic, 'overview')}.md"
    overview_audio = config.GENERATED_AUDIO_DIR / storage.topic_audio_filename(topic, "overview")
    overview_script.write_text("# Overview Script\nWelcome back.\n", encoding="utf-8")
    overview_audio.write_bytes(b"ID3-overview-audio")

    def apply(item: dict) -> None:
        item["status"] = status
        item["research"].update(status="done", path=str(research_path), error=None)
        overview = item["variants"]["overview"]
        overview["status"] = status
        overview["script_path"] = str(overview_script)
        overview["audio_path"] = str(overview_audio)
        overview["published_title"] = storage.topic_variant_title(item, "overview")
        overview["script"].update(status="done", path=str(overview_script), model="gpt-test", error=None)
        overview["audio"].update(
            status="done",
            path=str(overview_audio),
            provider="elevenlabs",
            voice="v1",
            voice_id="v1",
            model="m1",
            segment_count=1,
            duration_seconds=210,
            error=None,
        )
        if status == "published":
            overview["publish"].update(
                status="done",
                public_url=f"https://pod.example.com/audio/{overview_audio.name}",
                completed_at="2026-12-14T12:00:00+00:00",
                error=None,
            )

    return storage.update_topic(topic["id"], apply)


def test_artifact_resolution_falls_back_to_runtime_directory_and_handles_missing():
    topic = _seed_topic_with_artifacts()
    research_name = config.GENERATED_RESEARCH_DIR / f"{storage.topic_artifact_stem(topic)}.md"
    script_name = config.GENERATED_SCRIPTS_DIR / f"{storage.topic_artifact_stem(topic, 'overview')}.md"
    audio_name = config.GENERATED_AUDIO_DIR / storage.topic_audio_filename(topic, "overview")

    relocated = storage.update_topic(
        topic["id"],
        lambda item: (
            item["research"].update(path=f"/container/path/{research_name.name}"),
            item["variants"]["overview"]["script"].update(path=f"/container/path/{script_name.name}"),
            item["variants"]["overview"]["audio"].update(path=f"/container/path/{audio_name.name}"),
        ),
    )

    assert artifacts.resolve_research_file(relocated) == research_name
    assert artifacts.resolve_variant_script_file(relocated, "overview") == script_name
    assert artifacts.resolve_variant_audio_file(relocated, "overview") == audio_name
    assert artifacts.resolve_variant_script_file(relocated, "unknown") is None
    assert artifacts.resolve_variant_audio_file(relocated, "unknown") is None
    assert artifacts.read_variant_script_text(relocated, "deep_dive") is None

    empty = storage.create_topic("No artifacts yet", overview=True, deep_dive=False)
    assert artifacts.read_research_text(empty) is None
    assert artifacts.read_variant_script_text(empty, "overview") is None
    assert artifacts.resolve_variant_audio_file(empty, "overview") is None


def test_api_topics_list_filters_and_validates(client):
    _, test_client = client
    first = _seed_topic_with_artifacts(prompt="Weekly AI news", framing="news", status="published", external_ref="news-w50")
    second = _seed_topic_with_artifacts(prompt="Distributed locks", framing="software_engineering", status="generated", external_ref="se-1")
    deleted = _seed_topic_with_artifacts(prompt="Hidden", framing="news", status="published")
    storage.unpublish_topic(deleted["id"])

    all_response = test_client.get("/api/topics")
    assert all_response.status_code == 200
    topics = all_response.get_json()["topics"]
    assert [item["id"] for item in topics] == [second["id"], first["id"]]

    assert [item["id"] for item in test_client.get("/api/topics?framing=news").get_json()["topics"]] == [first["id"]]
    assert [item["id"] for item in test_client.get("/api/topics?status=generated").get_json()["topics"]] == [second["id"]]
    assert [item["id"] for item in test_client.get("/api/topics?external_ref=news-w50").get_json()["topics"]] == [first["id"]]
    assert len(test_client.get("/api/topics?limit=1").get_json()["topics"]) == 1

    assert test_client.get("/api/topics?limit=abc").status_code == 422
    assert test_client.get("/api/topics?limit=0").status_code == 422
    assert test_client.get("/api/topics?limit=101").status_code == 422
    assert test_client.get("/api/topics?framing=poetry").status_code == 422


def test_api_topic_detail_and_artifact_routes_return_safe_metadata_and_markdown(client):
    _, test_client = client
    topic = _seed_topic_with_artifacts(prompt="Read API topic", framing="news", external_ref="ref-1")

    detail_response = test_client.get(f"/api/topics/{topic['id']}")
    assert detail_response.status_code == 200
    detail = detail_response.get_json()
    assert detail["id"] == topic["id"]
    assert detail["framing"] == "news"
    assert detail["external_ref"] == "ref-1"
    assert detail["research"] == {
        "status": "done",
        "available": True,
        "url": f"/api/topics/{topic['id']}/research",
    }
    assert detail["variants"]["overview"]["script"]["available"] is True
    assert detail["variants"]["overview"]["script"]["url"] == f"/api/topics/{topic['id']}/variants/overview/script"
    assert detail["variants"]["overview"]["audio"]["available"] is True
    assert detail["variants"]["overview"]["audio"]["url"] == f"/topics/{topic['id']}/variants/overview/audio?r=1"
    assert str(config.GENERATED_RESEARCH_DIR) not in detail_response.get_data(as_text=True)

    research_response = test_client.get(f"/api/topics/{topic['id']}/research")
    assert research_response.status_code == 200
    assert research_response.mimetype == "text/markdown"
    assert "Key verified facts." in research_response.get_data(as_text=True)

    script_response = test_client.get(f"/api/topics/{topic['id']}/variants/overview/script")
    assert script_response.status_code == 200
    assert script_response.mimetype == "text/markdown"
    assert "Welcome back." in script_response.get_data(as_text=True)

    with test_client.get(f"/topics/{topic['id']}/variants/overview/audio") as audio_response:
        assert audio_response.status_code == 200
        assert audio_response.mimetype == "audio/mpeg"
        assert audio_response.data == b"ID3-overview-audio"


def test_api_and_audio_routes_return_404_for_missing_deleted_or_unavailable_artifacts(client):
    _, test_client = client
    empty = storage.create_topic("Still queued", overview=True, deep_dive=False)

    assert test_client.get("/api/topics/missing").status_code == 404
    assert test_client.get("/api/topics/missing/research").status_code == 404
    assert test_client.get("/api/topics/missing/variants/overview/script").status_code == 404
    assert test_client.get("/topics/missing/variants/overview/audio").status_code == 404

    assert test_client.get(f"/api/topics/{empty['id']}/research").status_code == 404
    assert test_client.get(f"/api/topics/{empty['id']}/variants/overview/script").status_code == 404
    assert test_client.get(f"/api/topics/{empty['id']}/variants/unknown/script").status_code == 404
    assert test_client.get(f"/topics/{empty['id']}/variants/overview/audio").status_code == 404

    storage.unpublish_topic(empty["id"])
    assert test_client.get(f"/api/topics/{empty['id']}").status_code == 404


@pytest.mark.parametrize("async_request", [False, True])
@pytest.mark.parametrize("stage", ["script", "audio"])
def test_regenerate_route_requeues_stage_and_wakes_worker(client, monkeypatch, async_request, stage):
    flask_app, test_client = client
    topic = _seed_topic_with_artifacts()
    wakes = []
    monkeypatch.setattr(flask_app.config["WORKER"], "wake", lambda: wakes.append(True))

    response = test_client.post(
        f"/topics/{topic['id']}/variants/overview/regenerate/{stage}",
        headers={"X-Requested-With": "XMLHttpRequest"} if async_request else {},
    )
    assert response.status_code == (204 if async_request else 302)
    assert wakes == [True]
    updated = storage.get_topic(topic["id"])
    assert updated["variants"]["overview"]["audio_revision"] == 2
    assert updated["variants"]["overview"][stage]["status"] == "queued"


def test_regenerate_route_handles_404_and_409(client):
    _, test_client = client
    queued = storage.create_topic("Not ready", overview=True, deep_dive=False)

    assert test_client.post("/topics/missing/variants/overview/regenerate/script").status_code == 404
    assert test_client.post(f"/topics/{queued['id']}/variants/overview/regenerate/script").status_code == 409
    assert test_client.post(f"/topics/{queued['id']}/variants/unknown/regenerate/script").status_code == 409
    assert test_client.post(f"/topics/{queued['id']}/variants/overview/regenerate/research").status_code == 409
