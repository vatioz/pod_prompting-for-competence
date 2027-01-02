from __future__ import annotations

from datetime import datetime, timedelta
import importlib
from pathlib import Path

import pytest


def _write_runtime_fixture(runtime_dir: Path) -> None:
    (runtime_dir / "config").mkdir(parents=True, exist_ok=True)
    (runtime_dir / "data").mkdir(parents=True, exist_ok=True)
    (runtime_dir / "generated" / "audio").mkdir(parents=True, exist_ok=True)
    (runtime_dir / "generated" / "scripts").mkdir(parents=True, exist_ok=True)
    (runtime_dir / "generated" / "research").mkdir(parents=True, exist_ok=True)
    (runtime_dir / "config" / "podcast.yaml").write_text(
        "\n".join(
            [
                "podcast:",
                "  title: Prompting for Competence",
                "  description: Personal learning podcast feed generated from queued topics.",
                "  author: vatioz",
                "  base_url: https://pod.example.com",
                "  language: en-us",
                "worker:",
                "  poll_seconds: 1",
                "research:",
                "  provider: azure_foundry",
                "script:",
                "  provider: azure_foundry",
                "tts:",
                "  provider: elevenlabs",
                "publishing:",
                "  target: app_hosted",
                f"  export_dir: {runtime_dir / 'publish'}",
                "  auto_publish: false",
                "ui:",
                "  recent_topics_limit: 12",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _reload_modules():
    import app.app as app_module
    import app.config as config
    import app.feedgen as feedgen
    import app.publisher as publisher
    import app.storage as storage
    import app.worker as worker

    modules = [config, storage, feedgen, publisher, worker, app_module]
    for module in modules:
        importlib.reload(module)
    return {
        "app": app_module,
        "config": config,
        "publisher": publisher,
        "storage": storage,
        "worker": worker,
    }


def _build_test_app(modules, monkeypatch):
    monkeypatch.setattr(modules["worker"].DummyWorker, "start", lambda self: None)
    app = modules["app"].create_app()
    app.config["TESTING"] = True
    return app


def _create_published_topic(modules, prompt: str = "Remove me from feed") -> dict:
    storage = modules["storage"]
    config = modules["config"]
    publisher = modules["publisher"]

    topic = storage.create_topic(prompt=prompt, overview=True, deep_dive=False)
    audio_path = config.GENERATED_AUDIO_DIR / f"{topic['episode_number']:03d}_{topic['slug']}-overview-{topic['id']}.mp3"
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    audio_path.write_bytes(b"ID3web-ui-test")

    def apply(item: dict) -> None:
        item["status"] = "published"
        item["research"]["status"] = "done"
        item["research"]["path"] = str(config.GENERATED_RESEARCH_DIR / f"{topic['episode_number']:03d}_{topic['slug']}-{topic['id']}.md")
        item["variants"]["overview"].update(
            {
                "status": "published",
                "audio_path": str(audio_path),
                "published_title": f"Episode {topic['episode_number']:03d} — {item['prompt']} — Overview",
                "script": {"status": "done", "path": None, "model": "gpt-test", "error": None},
                "audio": {
                    "status": "done",
                    "path": str(audio_path),
                    "provider": "elevenlabs",
                    "voice": "test-voice",
                    "voice_id": "test-voice",
                    "model": "test-model",
                    "segment_count": 1,
                    "duration_seconds": None,
                    "error": None,
                },
                "publish": {
                    "status": "done",
                    "public_url": f"https://pod.example.com/audio/{audio_path.name}",
                    "completed_at": "2026-06-14T00:00:00+00:00",
                    "error": None,
                },
            }
        )

    storage.update_topic(topic["id"], apply)
    publisher.rebuild_publish_outputs(config.load_config())
    return storage.get_topic(topic["id"])


def test_submit_route_creates_topic_with_episode_number_instructions_and_async_response(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={
                "prompt": "UI refresh topic",
                "variant_overview": "on",
                "instructions": "Explain like I'm 5, then connect it back to production engineering.",
                "framing": "news",
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        body = client.get("/").get_data(as_text=True)
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 204
    assert len(state["topics"]) == 1
    assert state["topics"][0]["episode_number"] == 1
    assert state["topics"][0]["user_inputs"]["instructions"] == "Explain like I'm 5, then connect it back to production engineering."
    assert state["topics"][0]["user_inputs"]["framing"] == "news"
    assert state["topics"][0]["variants"]["overview"]["enabled"] is True
    assert state["topics"][0]["variants"]["deep_dive"]["enabled"] is False
    assert "Episode 001" in body
    assert '<span class="framing-badge">News report</span>' in body
    assert '<option value="software_engineering" selected>Software engineering</option>' in body
    assert 'data-topics-url="/ui/topics"' in body


def test_submit_route_rejects_unknown_framing(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={"prompt": "Made-up framing", "variant_overview": "on", "framing": "poetry"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 422
    assert response.get_json() == {"error": "Unknown framing 'poetry'. Available framings: software_engineering, general, news"}
    assert state == {"topics": []}


def test_submit_route_async_validation_error_returns_json_and_does_not_create_topic(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={"prompt": "   ", "variant_overview": "on"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 422
    assert response.is_json
    assert response.get_json() == {"error": "Prompt is required"}
    assert state == {"topics": []}


def test_submit_route_async_requires_at_least_one_variant(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={
                "prompt": "Need a validation error",
                "instructions": "Keep the entered instructions visible.",
            },
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 422
    assert response.is_json
    assert response.get_json() == {"error": "Select at least one episode variant"}
    assert state == {"topics": []}


def test_submit_route_sync_validation_error_rerenders_form_with_message_and_entered_values(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={
                "prompt": "Need a validation error",
                "instructions": "Keep the entered instructions visible.",
                "framing": "general",
            },
        )
        body = response.get_data(as_text=True)
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 422
    assert "Select at least one episode variant" in body
    assert "Need a validation error" in body
    assert "Keep the entered instructions visible." in body
    assert '<option value="general" selected>General</option>' in body
    assert 'name="variant_overview" checked' not in body
    assert 'name="variant_deep_dive" checked' not in body
    assert state == {"topics": []}


def test_topics_fragment_shows_episode_badge_and_collapsible_markup(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    modules["storage"].create_topic(prompt="Episode list view", overview=True, deep_dive=False)
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.get("/ui/topics")
        body = response.get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 200
    assert '<details class="topic" data-topic-id="' in body
    assert '<summary class="topic-summary">' in body
    assert "Episode 001" in body
    assert '<span class="framing-badge">Software engineering</span>' in body
    assert "Details" in body


def test_topics_fragment_shows_saved_instructions_in_details(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    modules["storage"].create_topic(
        prompt="Steer this script",
        overview=True,
        deep_dive=False,
        instructions="Focus on failure modes and compare it to VPNs.",
    )
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.get("/ui/topics")
        body = response.get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 200
    assert "Additional instructions" in body
    assert "Focus on failure modes and compare it to VPNs." in body


def test_refresh_script_preserves_open_topic_details(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    topic = modules["storage"].create_topic(prompt="Keep details open", overview=True, deep_dive=False)
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        body = client.get("/ui/topics").get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert f'data-topic-id="{topic["id"]}"' in body


def test_unpublish_route_hides_topic_from_list_and_feed(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    topic = _create_published_topic(modules)
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            f"/topics/{topic['id']}/unpublish",
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        updated = modules["storage"].get_topic(topic["id"])
        fragment = client.get("/ui/topics").get_data(as_text=True)
        index_body = client.get("/").get_data(as_text=True)
        feed_text = modules["config"].GENERATED_FEED_PATH.read_text(encoding="utf-8")
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 204
    assert updated["deleted"] is True
    assert updated["status"] == "unpublished"
    assert topic["prompt"] not in fragment
    assert topic["prompt"] not in index_body
    assert topic["id"] not in feed_text


def test_index_includes_auto_refresh_script_remove_from_feed_action_and_feed_link(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    _create_published_topic(modules, prompt="Refresh me")
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.get("/")
        body = response.get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 200
    assert 'src="/static/app.js"' in body
    assert 'data-refresh-interval-seconds="5"' in body
    assert 'data-async="true"' in body
    assert 'name="instructions"' in body
    assert 'Used for both research and script writing.' in body
    assert 'name="variant_overview" checked' in body
    assert 'name="variant_deep_dive"' in body
    assert 'name="variant_deep_dive" checked' not in body
    assert 'Remove From Feed' in body
    assert 'Feed: <a href="https://pod.example.com/feed.xml">https://pod.example.com/feed.xml</a>' in body
    assert 'Publishing Status' not in body
    assert 'Static Listener Context' not in body


@pytest.mark.parametrize(
    "target,public_base_url,expected",
    [
        ("app_hosted", "https://public.example.com/podcast", "https://pod.example.com/feed.xml"),
        ("local_export", "https://public.example.com/podcast/", "https://public.example.com/podcast/feed.xml"),
        ("local_export", "", "https://pod.example.com/feed.xml"),
    ],
)
def test_index_feed_link_follows_publishing_mode(tmp_path, monkeypatch, target, public_base_url, expected):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    config_path = runtime_dir / "config" / "podcast.yaml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace(
            "  target: app_hosted", f"  target: {target}\n  public_base_url: '{public_base_url}'"
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))
    app = _build_test_app(_reload_modules(), monkeypatch)
    try:
        body = app.test_client().get("/").get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert f'Feed: <a href="{expected}">{expected}</a>' in body


@pytest.fixture
def web_app(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))
    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    yield app, modules
    app.config["WORKER"].stop()


@pytest.mark.parametrize("action", ["retry", "unpublish", "variants/overview/publish"])
def test_unknown_topic_actions_return_not_found(web_app, action):
    app, _ = web_app
    with app.test_client() as client:
        response = client.post(f"/topics/missing/{action}")
        assert response.status_code == 404


def test_synchronous_submit_redirects_and_wakes_worker(web_app, monkeypatch):
    app, modules = web_app
    wakes = []
    monkeypatch.setattr(app.config["WORKER"], "wake", lambda: wakes.append(True))
    response = app.test_client().post("/submit", data={"prompt": "Synchronous submission", "variant_overview": "on"})
    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    assert wakes == [True]
    assert modules["storage"].load_state()["topics"][0]["prompt"] == "Synchronous submission"


@pytest.mark.parametrize("async_request", [False, True])
def test_retry_route_wakes_worker_and_preserves_research_when_possible(web_app, monkeypatch, async_request):
    app, modules = web_app
    topic = modules["storage"].create_topic("Retry route", True, False)
    modules["storage"].update_topic(topic["id"], lambda item: item["research"].update(status="failed", error="provider unavailable"))
    wakes = []
    monkeypatch.setattr(app.config["WORKER"], "wake", lambda: wakes.append(True))
    response = app.test_client().post(f"/topics/{topic['id']}/retry", headers={"X-Requested-With": "XMLHttpRequest"} if async_request else {})
    assert response.status_code == (204 if async_request else 302)
    if not async_request:
        assert response.headers["Location"] == "/"
    assert wakes == [True]
    updated = modules["storage"].get_topic(topic["id"])
    assert updated["research"]["status"] == "queued"
    assert updated["research"]["error"] is None


def _create_generated_topic(modules):
    topic = modules["storage"].create_topic("Manual publish", True, False)
    modules["storage"].update_topic(topic["id"], lambda item: item["variants"]["overview"].update(status="generated"))
    return topic


@pytest.mark.parametrize("async_request", [False, True])
def test_publish_route_requests_publish_and_wakes_worker(web_app, monkeypatch, async_request):
    app, modules = web_app
    topic = _create_generated_topic(modules)
    wakes = []
    monkeypatch.setattr(app.config["WORKER"], "wake", lambda: wakes.append(True))
    response = app.test_client().post(
        f"/topics/{topic['id']}/variants/overview/publish",
        headers={"X-Requested-With": "XMLHttpRequest"} if async_request else {},
    )
    assert response.status_code == (204 if async_request else 302)
    assert wakes == [True]
    assert modules["storage"].get_topic(topic["id"])["variants"]["overview"]["publish"]["status"] == "requested"


@pytest.mark.parametrize("variant_name", ["overview", "deep_dive", "unknown"])
def test_publish_route_rejects_variants_that_are_not_generated(web_app, variant_name):
    app, modules = web_app
    topic = modules["storage"].create_topic("Not ready", True, False)
    response = app.test_client().post(f"/topics/{topic['id']}/variants/{variant_name}/publish")
    assert response.status_code == 409
    assert modules["storage"].get_topic(topic["id"])["variants"]["overview"]["publish"]["status"] == "queued"


def test_publish_button_shows_only_for_generated_variants_when_auto_publish_is_off(web_app):
    app, modules = web_app
    topic = _create_generated_topic(modules)
    action = f'action="/topics/{topic["id"]}/variants/overview/publish"'
    client = app.test_client()

    assert action in client.get("/ui/topics").get_data(as_text=True)

    app.config["APP_CONFIG"]["publishing"]["auto_publish"] = True
    assert action not in client.get("/ui/topics").get_data(as_text=True)

    app.config["APP_CONFIG"]["publishing"]["auto_publish"] = False
    modules["storage"].request_publish(topic["id"], "overview")
    body = client.get("/ui/topics").get_data(as_text=True)
    assert action not in body
    assert "status-requested" in body


def test_synchronous_unpublish_redirects_and_rebuilds_feed(web_app):
    app, modules = web_app
    topic = _create_published_topic(modules)
    response = app.test_client().post(f"/topics/{topic['id']}/unpublish")
    assert response.status_code == 302
    assert response.headers["Location"] == "/"
    assert modules["storage"].get_topic(topic["id"])["deleted"] is True
    assert topic["id"] not in modules["config"].GENERATED_FEED_PATH.read_text(encoding="utf-8")


@pytest.mark.parametrize("suffix,mime", [(".mp3", "audio/mpeg"), (".m4a", "audio/mp4"), (".wav", "audio/wav"), (".opaque", "application/octet-stream")])
def test_audio_routes_serve_bytes_and_strip_directory_components(web_app, suffix, mime):
    app, modules = web_app
    filename = f"unit-audio{suffix}"
    (modules["config"].GENERATED_AUDIO_DIR / filename).write_bytes(b"unit-audio")
    with app.test_client().get(f"/audio/ignored/{filename}") as response:
        assert response.status_code == 200
        assert response.mimetype == mime
        assert response.data == b"unit-audio"


def test_missing_audio_is_not_found_and_unknown_image_has_safe_mime(web_app):
    app, modules = web_app
    assert app.test_client().get("/audio/missing.mp3").status_code == 404
    images = modules["config"].GENERATED_IMAGES_DIR
    images.mkdir(parents=True, exist_ok=True)
    (images / "cover.opaque-unit-extension").write_bytes(b"unit-image")
    with app.test_client().get("/images/ignored/cover.opaque-unit-extension") as response:
        assert response.status_code == 200
        assert response.mimetype == "application/octet-stream"
        assert response.data == b"unit-image"


def test_feed_route_regenerates_missing_feed(web_app):
    app, modules = web_app
    feed = modules["config"].GENERATED_FEED_PATH
    feed.unlink()
    with app.test_client().get("/feed.xml") as response:
        assert response.status_code == 200
        assert response.mimetype == "application/rss+xml"
        assert b"<rss" in response.data
    assert feed.exists()


def test_index_hides_internal_debug_details_when_topics_are_rendered(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    topic = _create_published_topic(modules, prompt="Hide debug details")
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.get("/")
        body = response.get_data(as_text=True)
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 200
    assert str(modules["config"].GENERATED_RESEARCH_DIR) not in body
    assert str(modules["config"].GENERATED_AUDIO_DIR) not in body
    assert topic["slug"] not in body
    assert 'Publishing Status' not in body
    assert 'Static Listener Context' not in body


def test_submit_route_stores_the_period_and_ignores_a_repeated_external_ref(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()
    form = {
        "prompt": "Weekly AI news",
        "variant_overview": "on",
        "period_start": "2026-12-09",
        "period_end": "2026-12-16",
        "external_ref": "weekly-ai-news-2026-W50",
    }

    try:
        responses = [client.post("/submit", data=form, headers={"X-Requested-With": "XMLHttpRequest"}) for _ in range(2)]
        fragment = client.get("/ui/topics").get_data(as_text=True)
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert [response.status_code for response in responses] == [204, 204]
    assert len(state["topics"]) == 1
    assert state["topics"][0]["period"] == {"start": "2026-12-09", "end": "2026-12-16"}
    assert state["topics"][0]["external_ref"] == "weekly-ai-news-2026-W50"
    assert "2026-12-09 to 2026-12-16" in fragment


def test_submit_route_defaults_an_empty_period_end_to_today(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()
    today = datetime.now().astimezone().date()

    try:
        response = client.post(
            "/submit",
            data={"prompt": "Since last week", "variant_overview": "on", "period_start": (today - timedelta(days=7)).isoformat()},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 204
    assert state["topics"][0]["period"] == {"start": (today - timedelta(days=7)).isoformat(), "end": today.isoformat()}


def test_submit_route_rejects_an_end_without_a_start_and_keeps_the_form_values(tmp_path, monkeypatch):
    runtime_dir = tmp_path / "runtime"
    _write_runtime_fixture(runtime_dir)
    monkeypatch.setenv("POD_RUNTIME_DIR", str(runtime_dir))

    modules = _reload_modules()
    app = _build_test_app(modules, monkeypatch)
    client = app.test_client()

    try:
        response = client.post(
            "/submit",
            data={"prompt": "Half a window", "variant_overview": "on", "period_end": "2026-12-09", "external_ref": "keep-me"},
        )
        body = response.get_data(as_text=True)
        state = modules["storage"].load_state()
    finally:
        app.config["WORKER"].stop()

    assert response.status_code == 422
    assert "Period needs both a start and an end date" in body
    assert 'value="2026-12-09"' in body
    assert 'value="keep-me"' in body
    assert state["topics"] == []


def test_topics_fragment_renders_review_previews_audio_player_and_regeneration_controls(web_app):
    app, modules = web_app
    storage = modules["storage"]
    config = modules["config"]
    topic = storage.create_topic("Reviewable episode", True, False)

    research_path = config.GENERATED_RESEARCH_DIR / f"{storage.topic_artifact_stem(topic)}.md"
    script_path = config.GENERATED_SCRIPTS_DIR / f"{storage.topic_artifact_stem(topic, 'overview')}.md"
    audio_path = config.GENERATED_AUDIO_DIR / f"{storage.topic_artifact_stem(topic, 'overview')}-r2.mp3"
    research_path.write_text("# Research\nNotes", encoding="utf-8")
    script_path.write_text("# Script\nText", encoding="utf-8")
    audio_path.write_bytes(b"ID3-rev2")

    def apply_generated(item: dict) -> None:
        item["status"] = "generated"
        item["research"].update(status="done", path=str(research_path))
        overview = item["variants"]["overview"]
        overview["status"] = "generated"
        overview["audio_revision"] = 2
        overview["script_path"] = str(script_path)
        overview["audio_path"] = str(audio_path)
        overview["script"].update(status="done", path=str(script_path))
        overview["audio"].update(status="done", path=str(audio_path))
        overview["publish"].update(status="queued")

    storage.update_topic(topic["id"], apply_generated)

    client = app.test_client()
    draft_html = client.get("/ui/topics").get_data(as_text=True)
    assert f'data-artifact-url="/api/topics/{topic["id"]}/research"' in draft_html
    assert f'data-artifact-url="/api/topics/{topic["id"]}/variants/overview/script"' in draft_html
    assert f'src="/topics/{topic["id"]}/variants/overview/audio?r=2"' in draft_html
    assert '<span class="revision-badge">Rev 2</span>' in draft_html
    assert "Not in the public feed yet" in draft_html
    assert f'action="/topics/{topic["id"]}/variants/overview/regenerate/script"' in draft_html
    assert f'action="/topics/{topic["id"]}/variants/overview/regenerate/audio"' in draft_html
    assert "data-confirm=" not in draft_html

    storage.update_topic(
        topic["id"],
        lambda item: (
            item.update(status="published"),
            item["variants"]["overview"].update(status="published"),
            item["variants"]["overview"]["publish"].update(status="done"),
        ),
    )

    published_manual = client.get("/ui/topics").get_data(as_text=True)
    assert "It will leave the public feed until you click Publish again." in published_manual

    app.config["APP_CONFIG"]["publishing"]["auto_publish"] = True
    published_auto = client.get("/ui/topics").get_data(as_text=True)
    assert "The updated episode will be republished to the feed automatically." in published_auto

