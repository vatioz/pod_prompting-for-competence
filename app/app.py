from __future__ import annotations

from datetime import datetime
import mimetypes
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, render_template, request, send_file, url_for

from .artifacts import (
    VALID_VARIANTS,
    filter_topics,
    read_research_text,
    read_variant_script_text,
    resolve_variant_audio_file,
    topic_summary,
)
from .config import GENERATED_AUDIO_DIR, GENERATED_FEED_PATH, GENERATED_IMAGES_DIR, ensure_runtime_dirs, load_config
from .framings import load_framings
from .publisher import public_feed_url, rebuild_publish_outputs, rebuild_publish_outputs_and_maybe_deploy
from .storage import (
    create_topic,
    get_topic,
    init_db,
    list_topics,
    regenerate_variant_stage,
    request_publish,
    retry_topic,
    unpublish_topic,
)
from .worker import DummyWorker


POLL_INTERVAL_SECONDS = 5


def _audio_mimetype(file_path: Path) -> str:
    suffix = file_path.suffix.lower()
    if suffix == ".mp3":
        return "audio/mpeg"
    if suffix == ".m4a":
        return "audio/mp4"
    if suffix == ".wav":
        return "audio/wav"
    return "application/octet-stream"


def _image_mimetype(file_path: Path) -> str:
    guessed, _ = mimetypes.guess_type(file_path.name)
    return guessed or "application/octet-stream"


def create_app() -> Flask:
    ensure_runtime_dirs()
    init_db()
    config = load_config()
    # Fail at startup rather than on the first submit when the framing catalog is broken.
    load_framings()
    app = Flask(__name__)
    app.config["APP_CONFIG"] = config
    app.config["WORKER"] = DummyWorker(config)

    @app.context_processor
    def _framing_context():
        catalog = load_framings()
        return {"framings": catalog.framings, "framing_label": catalog.label_for}

    def _recent_topics() -> list[dict]:
        recent_limit = config["ui"]["recent_topics_limit"]
        return list_topics(limit=recent_limit)

    def _wants_async_response() -> bool:
        return request.headers.get("X-Requested-With") == "XMLHttpRequest"

    def _manual_publish() -> bool:
        return not config["publishing"]["auto_publish"]

    def _topics_fragment_response():
        return render_template("_topics_list.html", topics=_recent_topics(), manual_publish=_manual_publish())

    def _render_index(*, validation_error: str | None = None, form_values: dict | None = None, status_code: int = 200):
        defaults = {
            "prompt": "",
            "instructions": "",
            "framing": load_framings().default.id,
            "period_start": "",
            "period_end": "",
            "external_ref": "",
            "variant_overview": True,
            "variant_deep_dive": False,
        }
        if form_values:
            defaults.update(form_values)
        return (
            render_template(
                "index.html",
                config=config,
                feed_url=public_feed_url(config),
                poll_interval_seconds=POLL_INTERVAL_SECONDS,
                topics=_recent_topics(),
                manual_publish=_manual_publish(),
                validation_error=validation_error,
                form_values=defaults,
            ),
            status_code,
        )

    @app.get("/")
    def index():
        return _render_index()

    @app.get("/ui/topics")
    def topics_fragment():
        return _topics_fragment_response()

    @app.post("/submit")
    def submit_topic():
        prompt = request.form.get("prompt", "")
        overview = request.form.get("variant_overview") == "on"
        deep_dive = request.form.get("variant_deep_dive") == "on"
        instructions = request.form.get("instructions", "")
        framing = request.form.get("framing", "")
        period_start = request.form.get("period_start", "")
        period_end = request.form.get("period_end", "")
        if period_start.strip() and not period_end.strip():
            # Only the form defaults the end; create_topic keeps requiring both for other callers.
            period_end = datetime.now().astimezone().date().isoformat()
        external_ref = request.form.get("external_ref", "")

        try:
            create_topic(
                prompt=prompt,
                overview=overview,
                deep_dive=deep_dive,
                instructions=instructions,
                framing=framing,
                period_start=period_start,
                period_end=period_end,
                external_ref=external_ref,
            )
        except ValueError as exc:
            message = str(exc)
            if _wants_async_response():
                return jsonify({"error": message}), 422
            return _render_index(
                validation_error=message,
                form_values={
                    "prompt": prompt,
                    "instructions": instructions,
                    "framing": framing,
                    "period_start": period_start,
                    "period_end": period_end,
                    "external_ref": external_ref,
                    "variant_overview": overview,
                    "variant_deep_dive": deep_dive,
                },
                status_code=422,
            )

        app.config["WORKER"].wake()
        if _wants_async_response():
            return ("", 204)
        return redirect(url_for("index"))

    @app.post("/topics/<topic_id>/retry")
    def retry_topic_route(topic_id: str):
        updated = retry_topic(topic_id)
        if not updated:
            abort(404)
        app.config["WORKER"].wake()
        if _wants_async_response():
            return ("", 204)
        return redirect(url_for("index"))

    @app.post("/topics/<topic_id>/variants/<variant_name>/publish")
    def publish_variant_route(topic_id: str, variant_name: str):
        try:
            updated = request_publish(topic_id, variant_name)
        except ValueError as exc:
            abort(409, description=str(exc))
        if not updated:
            abort(404)
        app.config["WORKER"].wake()
        if _wants_async_response():
            return ("", 204)
        return redirect(url_for("index"))

    @app.post("/topics/<topic_id>/variants/<variant_name>/regenerate/<stage>")
    def regenerate_variant_stage_route(topic_id: str, variant_name: str, stage: str):
        try:
            updated = regenerate_variant_stage(topic_id, variant_name, stage)
        except ValueError as exc:
            abort(409, description=str(exc))
        if not updated:
            abort(404)
        app.config["WORKER"].wake()
        if _wants_async_response():
            return ("", 204)
        return redirect(url_for("index"))

    def _active_topic(topic_id: str) -> dict | None:
        topic = get_topic(topic_id)
        if not topic or topic.get("deleted"):
            return None
        return topic

    @app.get("/topics/<topic_id>/variants/<variant_name>/audio")
    def variant_audio_route(topic_id: str, variant_name: str):
        topic = _active_topic(topic_id)
        if not topic:
            abort(404)
        file_path = resolve_variant_audio_file(topic, variant_name)
        if not file_path:
            abort(404)
        return send_file(file_path, mimetype=_audio_mimetype(file_path))

    @app.get("/api/topics")
    def api_list_topics():
        raw_limit = request.args.get("limit", "20")
        try:
            limit = int(raw_limit)
        except ValueError:
            return jsonify({"error": "limit must be an integer"}), 422
        try:
            topics = filter_topics(
                framing=request.args.get("framing"),
                status=request.args.get("status"),
                external_ref=request.args.get("external_ref"),
                limit=limit,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 422
        return jsonify({"topics": [topic_summary(topic) for topic in topics]})

    @app.get("/api/topics/<topic_id>")
    def api_get_topic(topic_id: str):
        topic = _active_topic(topic_id)
        if not topic:
            return jsonify({"error": "Topic not found"}), 404
        return jsonify(topic_summary(topic))

    @app.get("/api/topics/<topic_id>/research")
    def api_topic_research(topic_id: str):
        topic = _active_topic(topic_id)
        if not topic:
            return jsonify({"error": "Topic not found"}), 404
        text = read_research_text(topic)
        if text is None:
            return jsonify({"error": "Research artifact is not available"}), 404
        return app.response_class(text, mimetype="text/markdown")

    @app.get("/api/topics/<topic_id>/variants/<variant_name>/script")
    def api_variant_script(topic_id: str, variant_name: str):
        topic = _active_topic(topic_id)
        if not topic:
            return jsonify({"error": "Topic not found"}), 404
        if variant_name not in VALID_VARIANTS:
            return jsonify({"error": f"Unknown variant: {variant_name}"}), 404
        text = read_variant_script_text(topic, variant_name)
        if text is None:
            return jsonify({"error": f"Script artifact for '{variant_name}' is not available"}), 404
        return app.response_class(text, mimetype="text/markdown")

    @app.post("/topics/<topic_id>/unpublish")
    def unpublish_topic_route(topic_id: str):
        updated = unpublish_topic(topic_id)
        if not updated:
            abort(404)
        rebuild_publish_outputs_and_maybe_deploy(config, deploy=True)
        if _wants_async_response():
            return ("", 204)
        return redirect(url_for("index"))

    @app.get("/feed.xml")
    def generated_feed():
        if not GENERATED_FEED_PATH.exists():
            rebuild_publish_outputs(config)
        return send_file(GENERATED_FEED_PATH, mimetype="application/rss+xml")

    def _send_audio(filename: str):
        file_path = GENERATED_AUDIO_DIR / Path(filename).name
        if not file_path.exists():
            abort(404)
        return send_file(file_path, mimetype=_audio_mimetype(file_path))

    @app.get("/audio/<path:filename>")
    def audio(filename: str):
        return _send_audio(filename)

    @app.get("/images/<path:filename>")
    def image(filename: str):
        file_path = GENERATED_IMAGES_DIR / Path(filename).name
        if not file_path.exists():
            abort(404)
        return send_file(file_path, mimetype=_image_mimetype(file_path))

    worker = app.config["WORKER"]
    worker.start()
    rebuild_publish_outputs(config)
    return app
