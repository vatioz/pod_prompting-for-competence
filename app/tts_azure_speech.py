from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import time
import zipfile
from pathlib import Path
from urllib import parse
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from xml.sax.saxutils import escape, quoteattr

from .script_writer import split_spoken_paragraphs, spoken_text_from_markdown

logger = logging.getLogger(__name__)

_MODES = ("sync", "batch", "auto")
_BATCH_API_VERSION = "2024-04-01"
_HD_VOICE_RE = re.compile(r":DragonHD", re.IGNORECASE)
_DEFAULT_WORDS_PER_MINUTE = 150.0
_OUTPUT_FORMAT_ENUMS = {
    "audio-16khz-32kbitrate-mono-mp3": "Audio16Khz32KBitRateMonoMp3",
    "audio-16khz-64kbitrate-mono-mp3": "Audio16Khz64KBitRateMonoMp3",
    "audio-24khz-48kbitrate-mono-mp3": "Audio24Khz48KBitRateMonoMp3",
    "audio-24khz-96kbitrate-mono-mp3": "Audio24Khz96KBitRateMonoMp3",
    "audio-48khz-192kbitrate-mono-mp3": "Audio48Khz192KBitRateMonoMp3",
    "riff-16khz-16bit-mono-pcm": "Riff16Khz16BitMonoPcm",
    "riff-24khz-16bit-mono-pcm": "Riff24Khz16BitMonoPcm",
}


def synthesize_script_to_mp3(script_path: Path, output_path: Path, tts_config: dict) -> dict:
    script_markdown = script_path.read_text(encoding="utf-8")
    spoken_text = spoken_text_from_markdown(script_markdown)
    return synthesize_text_to_mp3(spoken_text=spoken_text, output_path=output_path, tts_config=tts_config)


def synthesize_text_to_mp3(spoken_text: str, output_path: Path, tts_config: dict) -> dict:
    mode = (tts_config.get("mode") or "auto").strip().lower()
    if mode not in _MODES:
        raise RuntimeError(f"Unsupported Azure Speech tts.mode '{mode}'. Supported modes: {', '.join(_MODES)}")

    endpoint = _base_endpoint(tts_config.get("speech_endpoint") or "")
    region = (tts_config.get("speech_region") or "").strip()
    api_key_env = (tts_config.get("speech_api_key_env") or "AZURE_SPEECH_KEY").strip()
    api_key = (tts_config.get("speech_api_key") or os.getenv(api_key_env) or "").strip()
    voice = (tts_config.get("speech_voice") or "").strip()
    output_format = (tts_config.get("speech_output_format") or "audio-24khz-96kbitrate-mono-mp3").strip()

    if not endpoint and not region:
        raise RuntimeError("Either tts.speech_endpoint or tts.speech_region is required when tts.provider is set to azure_speech")
    if not api_key:
        raise RuntimeError(f"Azure Speech API key is required in env var {api_key_env} when tts.provider is set to azure_speech")
    if not voice:
        raise RuntimeError("tts.speech_voice is required when tts.provider is set to azure_speech")

    paragraphs = split_spoken_paragraphs(spoken_text)
    if not paragraphs:
        raise RuntimeError("Cannot send empty script text to Azure Speech")

    estimated_minutes = estimate_duration_minutes(" ".join(paragraphs))
    max_minutes = float(tts_config.get("speech_sync_max_minutes") or 9.5)
    if mode == "batch" or (mode == "auto" and estimated_minutes > max_minutes):
        return _synthesize_batch(
            paragraphs=paragraphs,
            output_path=output_path,
            voice=(tts_config.get("speech_batch_voice") or "").strip() or voice,
            output_format=output_format,
            endpoint=endpoint or f"https://{region}.api.cognitive.microsoft.com",
            api_key=api_key,
            tts_config=tts_config,
        )
    if estimated_minutes > max_minutes:
        raise RuntimeError(
            f"Azure Speech sync estimated duration {estimated_minutes:.1f} minutes exceeds speech_sync_max_minutes={max_minutes:g}. Shorten the script or set tts.mode to auto or batch."
        )
    return _synthesize_sync(
        paragraphs=paragraphs,
        output_path=output_path,
        voice=voice,
        output_format=output_format,
        endpoint=endpoint,
        region=region,
        api_key=api_key,
    )


def _synthesize_sync(*, paragraphs: list[str], output_path: Path, voice: str, output_format: str, endpoint: str, region: str, api_key: str) -> dict:
    speechsdk = _load_speechsdk()
    speech_config = _create_speech_config(speechsdk=speechsdk, api_key=api_key, endpoint=endpoint, region=region)
    speech_config.speech_synthesis_voice_name = voice
    output_enum = _resolve_output_format_enum(speechsdk, output_format)
    if output_enum is not None:
        speech_config.set_speech_synthesis_output_format(output_enum)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    audio_config = speechsdk.audio.AudioOutputConfig(filename=str(output_path))
    synthesizer = speechsdk.SpeechSynthesizer(speech_config=speech_config, audio_config=audio_config)
    result = synthesizer.speak_ssml_async(build_ssml(paragraphs, voice)).get()

    if result.reason == speechsdk.ResultReason.SynthesizingAudioCompleted:
        if not output_path.exists():
            raise RuntimeError("Azure Speech reported success but no audio file was written")
        audio_bytes = output_path.read_bytes()
        if not audio_bytes:
            raise RuntimeError("Azure Speech wrote an empty audio file")
        return {
            "provider": "azure_speech",
            "voice": voice,
            "voice_id": voice,
            "model": "speech_sync",
            "segment_count": 1,
            "bytes": len(audio_bytes),
            "path": str(output_path),
        }

    if result.reason == speechsdk.ResultReason.Canceled:
        details = result.cancellation_details
        reason = getattr(details, "reason", "unknown")
        error_details = getattr(details, "error_details", "")
        extra = f": {error_details}" if error_details else ""
        raise RuntimeError(f"Azure Speech synthesis canceled ({reason}){extra}")

    raise RuntimeError(f"Azure Speech synthesis failed with unexpected result reason: {result.reason}")


def _synthesize_batch(*, paragraphs: list[str], output_path: Path, voice: str, output_format: str, endpoint: str, api_key: str, tts_config: dict) -> dict:
    if _HD_VOICE_RE.search(voice):
        raise RuntimeError(
            f"Azure Speech voice '{voice}' is an HD voice, and HD voices only support real-time synthesis. "
            "Set tts.speech_batch_voice to a non-HD voice for batch synthesis."
        )
    ssml = build_ssml(paragraphs, voice)
    timeout = float(tts_config.get("timeout_seconds") or 90)
    poll_seconds = _number_setting(tts_config, "speech_batch_poll_seconds", 10.0)
    max_wait_minutes = _number_setting(tts_config, "speech_batch_timeout_minutes", 30.0)
    # The job ID is derived from the request, so a retry after a timeout or restart resumes the same job instead of paying for a new one.
    job_id = _batch_job_id(ssml, output_format)
    job_url = f"{endpoint}/texttospeech/batchsyntheses/{job_id}?api-version={_BATCH_API_VERSION}"
    headers = {"Ocp-Apim-Subscription-Key": api_key}

    job = _batch_request("GET", job_url, headers, timeout)
    if job and job.get("status") == "Failed":
        _batch_request("DELETE", job_url, headers, timeout)
        job = None
    if not job:
        job = _batch_request("PUT", job_url, headers, timeout, body={
            "inputKind": "SSML",
            "inputs": [{"content": ssml}],
            "properties": {"outputFormat": output_format},
        }) or {}

    deadline = time.monotonic() + max_wait_minutes * 60
    while job.get("status") not in ("Succeeded", "Failed"):
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"Azure Speech batch job {job_id} did not finish within speech_batch_timeout_minutes={max_wait_minutes:g} "
                f"(status {job.get('status') or 'unknown'}). Retry to keep waiting on the same job."
            )
        time.sleep(poll_seconds)
        job = _batch_request("GET", job_url, headers, timeout)
        if job is None:
            raise RuntimeError(f"Azure Speech batch job {job_id} disappeared before it finished")

    if job["status"] == "Failed":
        raise RuntimeError(f"Azure Speech batch job {job_id} failed{_batch_error_detail(job)}")
    result_url = (job.get("outputs") or {}).get("result")
    if not result_url:
        raise RuntimeError(f"Azure Speech batch job {job_id} succeeded without a result URL")
    # The result URL carries its own SAS token, so the Speech key is not sent to blob storage.
    try:
        with urlopen(Request(result_url), timeout=timeout) as response:
            archive = response.read()
    except (HTTPError, URLError) as exc:
        raise RuntimeError(f"Downloading Azure Speech batch job {job_id} results failed: {exc}") from exc
    audio_bytes = _audio_from_batch_results(archive, job_id)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    temp_path.write_bytes(audio_bytes)
    temp_path.replace(output_path)
    try:
        _batch_request("DELETE", job_url, headers, timeout)
    except RuntimeError as exc:
        logger.warning("Could not delete Azure Speech batch job %s: %s", job_id, exc)

    duration_ms = (job.get("properties") or {}).get("durationInMilliseconds")
    return {
        "provider": "azure_speech",
        "voice": voice,
        "voice_id": voice,
        "model": "speech_batch",
        "segment_count": 1,
        "bytes": len(audio_bytes),
        "path": str(output_path),
        "duration_seconds": round(float(duration_ms) / 1000, 3) if duration_ms else None,
    }


def _batch_job_id(ssml: str, output_format: str) -> str:
    digest = hashlib.sha256(f"{output_format}\n{ssml}".encode("utf-8")).hexdigest()
    return f"pod-{digest[:48]}"


def _batch_request(method: str, url: str, headers: dict, timeout: float, body: dict | None = None) -> dict | None:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request_headers = {**headers, "Content-Type": "application/json"} if data is not None else dict(headers)
    try:
        with urlopen(Request(url, data=data, headers=request_headers, method=method), timeout=timeout) as response:
            payload = response.read()
    except HTTPError as exc:
        if exc.code == 404 and method in ("GET", "DELETE"):
            return None
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        raise RuntimeError(f"Azure Speech batch {method} failed with HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"Azure Speech batch {method} request failed: {exc.reason}") from exc
    # GET and DELETE answer 204 with no body when the job doesn't exist.
    return json.loads(payload) if payload.strip() else None


def _batch_error_detail(job: dict) -> str:
    error = job.get("error") or (job.get("properties") or {}).get("error")
    if not error:
        return ""
    if isinstance(error, dict):
        return ": " + " ".join(str(error[key]) for key in ("code", "message") if error.get(key))
    return f": {error}"


def _audio_from_batch_results(archive: bytes, job_id: str) -> bytes:
    try:
        results = zipfile.ZipFile(io.BytesIO(archive))
    except zipfile.BadZipFile as exc:
        raise RuntimeError(f"Azure Speech batch job {job_id} results are not a ZIP archive") from exc
    with results:
        names = results.namelist()
        audio_name = None
        summary_name = next((name for name in names if name.endswith("summary.json")), None)
        if summary_name:
            summary = json.loads(results.read(summary_name))
            audio_name = next((item.get("audioFileName") for item in summary.get("results") or [] if item.get("audioFileName")), None)
        if audio_name not in names:
            audio_name = next((name for name in sorted(names) if re.fullmatch(r"\d{4}\.\w+", name)), None)
        if not audio_name:
            raise RuntimeError(f"Azure Speech batch job {job_id} results did not contain an audio file")
        audio_bytes = results.read(audio_name)
    if not audio_bytes:
        raise RuntimeError(f"Azure Speech batch job {job_id} returned an empty audio file")
    return audio_bytes


def _number_setting(tts_config: dict, key: str, default: float) -> float:
    value = tts_config.get(key)
    return default if value in (None, "") else float(value)


def build_ssml(paragraphs: list[str], voice: str) -> str:
    # <p> marks paragraph pauses on standard, DragonHD, and DragonHD Omni voices; <break> is unsupported on Omni.
    body = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs)
    return (
        f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang={quoteattr(_voice_locale(voice))}>'
        f"<voice name={quoteattr(voice)}>{body}</voice></speak>"
    )


def _voice_locale(voice: str) -> str:
    match = re.match(r"[a-z]{2,3}-[A-Za-z]{2,4}(?=-)", voice, re.IGNORECASE)
    return match.group(0) if match else "en-US"


def estimate_duration_minutes(spoken_text: str) -> float:
    words = len([part for part in spoken_text.split() if part])
    return words / _DEFAULT_WORDS_PER_MINUTE if words else 0.0


def _load_speechsdk():
    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError as exc:
        raise RuntimeError(
            "Azure Speech SDK is not installed. Add azure-cognitiveservices-speech to requirements and rebuild the app container."
        ) from exc
    return speechsdk


def _create_speech_config(*, speechsdk, api_key: str, endpoint: str, region: str):
    if endpoint:
        return speechsdk.SpeechConfig(subscription=api_key, endpoint=endpoint)
    return speechsdk.SpeechConfig(subscription=api_key, region=region)


def _resolve_output_format_enum(speechsdk, output_format: str):
    enum_name = _OUTPUT_FORMAT_ENUMS.get((output_format or "").strip().lower())
    if not enum_name:
        return None
    return getattr(speechsdk.SpeechSynthesisOutputFormat, enum_name, None)


def _base_endpoint(endpoint: str) -> str:
    cleaned = (endpoint or "").strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = parse.urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return cleaned
