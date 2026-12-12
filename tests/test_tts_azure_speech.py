from types import SimpleNamespace

import pytest


class _FakeSpeechConfig:
    def __init__(self, subscription=None, endpoint=None, region=None):
        self.subscription = subscription
        self.endpoint = endpoint
        self.region = region
        self.speech_synthesis_voice_name = None
        self.output_format = None

    def set_speech_synthesis_output_format(self, value):
        self.output_format = value


class _FakeAudioOutputConfig:
    def __init__(self, filename):
        self.filename = filename


class _FakeSynthesisResult:
    def __init__(self, reason, cancellation_details=None):
        self.reason = reason
        self.cancellation_details = cancellation_details


class _FakeSpeechSynthesizer:
    last_call = None
    result_reason = 'completed'
    cancellation_details = None

    def __init__(self, speech_config=None, audio_config=None):
        self.speech_config = speech_config
        self.audio_config = audio_config

    def speak_ssml_async(self, ssml):
        self.__class__.last_call = {
            'ssml': ssml,
            'speech_config': self.speech_config,
            'audio_config': self.audio_config,
        }
        if self.__class__.result_reason == 'completed':
            open(self.audio_config.filename, 'wb').write(b'ID3fake-azure-speech-mp3')
            result = _FakeSynthesisResult(_FakeSpeechSdk.ResultReason.SynthesizingAudioCompleted)
        else:
            result = _FakeSynthesisResult(
                _FakeSpeechSdk.ResultReason.Canceled,
                cancellation_details=self.__class__.cancellation_details,
            )
        return SimpleNamespace(get=lambda: result)


class _FakeSpeechSdk:
    class ResultReason:
        SynthesizingAudioCompleted = 'SynthesizingAudioCompleted'
        Canceled = 'Canceled'

    class SpeechSynthesisOutputFormat:
        Audio24Khz96KBitRateMonoMp3 = 'Audio24Khz96KBitRateMonoMp3'

    SpeechConfig = _FakeSpeechConfig
    SpeechSynthesizer = _FakeSpeechSynthesizer
    audio = SimpleNamespace(AudioOutputConfig=_FakeAudioOutputConfig)


def test_azure_speech_synthesizes_script_to_mp3_via_sdk_endpoint(tmp_path, monkeypatch):
    monkeypatch.setenv('AZURE_SPEECH_KEY', 'speech-test-key')
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, '_load_speechsdk', lambda: _FakeSpeechSdk)

    script_path = tmp_path / 'script.md'
    script_path.write_text(
        '# Overview\n\nHello and welcome to the podcast. Today we are exploring Model Context Protocol in practical engineering terms.',
        encoding='utf-8',
    )
    output_path = tmp_path / 'audio.mp3'

    meta = tts_azure_speech.synthesize_script_to_mp3(
        script_path=script_path,
        output_path=output_path,
        tts_config={
            'provider': 'azure_speech',
            'mode': 'sync',
            'speech_endpoint': 'https://example-speech-resource.cognitiveservices.azure.com/',
            'speech_api_key_env': 'AZURE_SPEECH_KEY',
            'speech_voice': 'en-US-Ava:DragonHDLatestNeural',
            'speech_output_format': 'audio-24khz-96kbitrate-mono-mp3',
            'speech_sync_max_minutes': 9.5,
        },
    )

    assert output_path.exists()
    assert output_path.read_bytes() == b'ID3fake-azure-speech-mp3'
    assert meta['provider'] == 'azure_speech'
    assert meta['voice'] == 'en-US-Ava:DragonHDLatestNeural'
    assert meta['voice_id'] == 'en-US-Ava:DragonHDLatestNeural'
    assert meta['model'] == 'speech_sync'
    assert meta['segment_count'] == 1

    call = _FakeSpeechSynthesizer.last_call
    assert call['speech_config'].subscription == 'speech-test-key'
    assert call['speech_config'].endpoint == 'https://example-speech-resource.cognitiveservices.azure.com'
    assert call['speech_config'].region is None
    assert call['speech_config'].speech_synthesis_voice_name == 'en-US-Ava:DragonHDLatestNeural'
    assert call['speech_config'].output_format == 'Audio24Khz96KBitRateMonoMp3'


def test_azure_speech_sends_paragraphs_as_ssml_without_title(tmp_path, monkeypatch):
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, '_load_speechsdk', lambda: _FakeSpeechSdk)
    script_path = tmp_path / 'script.md'
    script_path.write_text(
        '# MCP for Teams — Overview\n\nHello and **welcome**.\nStill the intro.\n\n'
        '## Section label\n\nCompare <tools> & [resources](https://example.com).\n',
        encoding='utf-8',
    )

    tts_azure_speech.synthesize_script_to_mp3(script_path, tmp_path / 'audio.mp3', {
        'speech_region': 'westus', 'speech_api_key': 'unit-key', 'speech_voice': 'de-DE-Seraphina:DragonHDLatestNeural',
    })

    assert _FakeSpeechSynthesizer.last_call['ssml'] == (
        '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="de-DE">'
        '<voice name="de-DE-Seraphina:DragonHDLatestNeural">'
        '<p>Hello and welcome. Still the intro.</p>'
        '<p>Compare &lt;tools&gt; &amp; resources.</p>'
        '</voice></speak>'
    )


def test_azure_speech_supports_region_only_config(tmp_path, monkeypatch):
    monkeypatch.setenv('AZURE_SPEECH_KEY', 'speech-test-key')
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, '_load_speechsdk', lambda: _FakeSpeechSdk)

    output_path = tmp_path / 'audio.mp3'
    meta = tts_azure_speech.synthesize_text_to_mp3(
        spoken_text='Hello from Azure Speech.',
        output_path=output_path,
        tts_config={
            'provider': 'azure_speech',
            'mode': 'sync',
            'speech_region': 'swedencentral',
            'speech_api_key_env': 'AZURE_SPEECH_KEY',
            'speech_voice': 'en-US-Ava:DragonHDLatestNeural',
            'speech_output_format': 'audio-24khz-96kbitrate-mono-mp3',
            'speech_sync_max_minutes': 9.5,
        },
    )

    assert meta['provider'] == 'azure_speech'
    call = _FakeSpeechSynthesizer.last_call
    assert call['speech_config'].endpoint is None
    assert call['speech_config'].region == 'swedencentral'


def test_azure_speech_fails_clearly_when_required_config_is_missing(tmp_path):
    from app.tts_azure_speech import synthesize_script_to_mp3

    script_path = tmp_path / 'script.md'
    script_path.write_text('# Overview\n\nHello there.', encoding='utf-8')
    output_path = tmp_path / 'audio.mp3'

    try:
        synthesize_script_to_mp3(
            script_path=script_path,
            output_path=output_path,
            tts_config={'provider': 'azure_speech', 'mode': 'sync'},
        )
        assert False, 'expected missing config to raise'
    except RuntimeError as exc:
        message = str(exc)
        assert 'speech_endpoint' in message or 'speech_region' in message or 'AZURE_SPEECH_KEY' in message or 'speech_voice' in message


def test_azure_speech_blocks_when_estimated_duration_exceeds_sync_limit(tmp_path, monkeypatch):
    monkeypatch.setenv('AZURE_SPEECH_KEY', 'speech-test-key')
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, '_load_speechsdk', lambda: _FakeSpeechSdk)

    output_path = tmp_path / 'audio.mp3'

    try:
        tts_azure_speech.synthesize_text_to_mp3(
            spoken_text='word ' * 1800,
            output_path=output_path,
            tts_config={
                'provider': 'azure_speech',
                'mode': 'sync',
                'speech_region': 'swedencentral',
                'speech_api_key_env': 'AZURE_SPEECH_KEY',
                'speech_voice': 'en-US-Ava:DragonHDLatestNeural',
                'speech_output_format': 'audio-24khz-96kbitrate-mono-mp3',
                'speech_sync_max_minutes': 9.5,
            },
        )
        assert False, 'expected estimated duration guard to raise'
    except RuntimeError as exc:
        assert 'estimated duration' in str(exc).lower()
        assert 'sync' in str(exc).lower()


def test_azure_speech_surfaces_sdk_cancellation_details(tmp_path, monkeypatch):
    monkeypatch.setenv('AZURE_SPEECH_KEY', 'speech-test-key')
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, '_load_speechsdk', lambda: _FakeSpeechSdk)
    _FakeSpeechSynthesizer.result_reason = 'canceled'
    _FakeSpeechSynthesizer.cancellation_details = SimpleNamespace(reason='Error', error_details='Resource not found')

    try:
        tts_azure_speech.synthesize_text_to_mp3(
            spoken_text='Hello from Azure Speech.',
            output_path=tmp_path / 'audio.mp3',
            tts_config={
                'provider': 'azure_speech',
                'mode': 'sync',
                'speech_endpoint': 'https://example-speech-resource.cognitiveservices.azure.com/',
                'speech_api_key_env': 'AZURE_SPEECH_KEY',
                'speech_voice': 'en-US-Ava:DragonHDLatestNeural',
                'speech_output_format': 'audio-24khz-96kbitrate-mono-mp3',
                'speech_sync_max_minutes': 9.5,
            },
        )
        assert False, 'expected sdk cancellation to raise'
    except RuntimeError as exc:
        assert 'Resource not found' in str(exc)
    finally:
        _FakeSpeechSynthesizer.result_reason = 'completed'
        _FakeSpeechSynthesizer.cancellation_details = None


@pytest.mark.parametrize("overrides,text,message", [
    ({"mode": "stream"}, "hello", "Unsupported Azure Speech tts.mode"),
    ({"speech_api_key": ""}, "hello", "API key is required"),
    ({"speech_voice": " "}, "hello", "speech_voice is required"),
    ({}, " \n\t ", "empty script"),
])
def test_azure_speech_validates_before_loading_sdk(tmp_path, monkeypatch, overrides, text, message):
    from app import tts_azure_speech

    config = {"speech_region": "westus", "speech_api_key": "unit-key", "speech_voice": "unit-voice", **overrides}
    monkeypatch.setattr(tts_azure_speech, "_load_speechsdk", lambda: pytest.fail("invalid request reached SDK"))
    with pytest.raises(RuntimeError, match=message):
        tts_azure_speech.synthesize_text_to_mp3(text, tmp_path / "audio.mp3", config)
    assert not (tmp_path / "audio.mp3").exists()


@pytest.mark.parametrize("reason,content,details,message", [
    (_FakeSpeechSdk.ResultReason.SynthesizingAudioCompleted, None, None, "no audio file"),
    (_FakeSpeechSdk.ResultReason.SynthesizingAudioCompleted, b"", None, "empty audio file"),
    (_FakeSpeechSdk.ResultReason.Canceled, None, SimpleNamespace(), "canceled \\(unknown\\)"),
    ("unexpected", None, None, "unexpected result reason: unexpected"),
])
def test_azure_speech_rejects_unsuccessful_sdk_results(tmp_path, monkeypatch, reason, content, details, message):
    from app import tts_azure_speech

    output = tmp_path / "audio.mp3"

    def speak(self, text):
        if content is not None:
            output.write_bytes(content)
        return SimpleNamespace(get=lambda: _FakeSynthesisResult(reason, details))

    monkeypatch.setattr(_FakeSpeechSynthesizer, "speak_ssml_async", speak)
    monkeypatch.setattr(tts_azure_speech, "_load_speechsdk", lambda: _FakeSpeechSdk)
    with pytest.raises(RuntimeError, match=message):
        tts_azure_speech.synthesize_text_to_mp3("hello", output, {
            "speech_region": "westus", "speech_api_key": "unit-key", "speech_voice": "unit-voice",
        })


def test_azure_speech_exact_duration_limit_and_unknown_output_format(tmp_path, monkeypatch):
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, "_load_speechsdk", lambda: _FakeSpeechSdk)
    config = {"mode": "sync", "speech_region": "westus", "speech_api_key": "unit-key", "speech_voice": "unit-voice",
              "speech_sync_max_minutes": 1, "speech_output_format": "sdk-default"}
    output = tmp_path / "audio.mp3"
    meta = tts_azure_speech.synthesize_text_to_mp3("word " * 150, output, config)
    assert meta["bytes"] == len(output.read_bytes())
    assert _FakeSpeechSynthesizer.last_call["speech_config"].output_format is None
    with pytest.raises(RuntimeError, match="exceeds speech_sync_max_minutes=1"):
        tts_azure_speech.synthesize_text_to_mp3("word " * 151, output, config)


def test_azure_speech_sdk_load_and_missing_dependency(monkeypatch):
    import sys
    from app import tts_azure_speech

    assert tts_azure_speech._load_speechsdk().SpeechConfig is not None
    monkeypatch.setitem(sys.modules, "azure.cognitiveservices.speech", None)
    with pytest.raises(RuntimeError, match="SDK is not installed") as exc:
        tts_azure_speech._load_speechsdk()
    assert isinstance(exc.value.__cause__, ImportError)


def test_azure_speech_accepts_non_url_endpoint(tmp_path, monkeypatch):
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, "_load_speechsdk", lambda: _FakeSpeechSdk)
    tts_azure_speech.synthesize_text_to_mp3("hello", tmp_path / "audio.mp3", {
        "speech_endpoint": " local-endpoint/ ", "speech_api_key": "unit-key", "speech_voice": "unit-voice",
    })
    assert _FakeSpeechSynthesizer.last_call["speech_config"].endpoint == "local-endpoint"


def _results_zip(files):
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _http_error(code, body=b""):
    import io
    from urllib.error import HTTPError

    return HTTPError("https://unit", code, "error", {}, io.BytesIO(body))


def _url_error():
    from urllib.error import URLError

    return URLError("dns down")


def _not_found():
    import io
    from urllib.error import HTTPError

    return HTTPError("https://unit", 404, "Not Found", {}, io.BytesIO(b""))


class _FakeBatchApi:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, request, timeout):
        import io
        import json

        self.requests.append(request)
        method, response = self.responses.pop(0)
        assert request.get_method() == method
        if isinstance(response, Exception):
            raise response
        return io.BytesIO(json.dumps(response).encode() if isinstance(response, dict) else response)


_BATCH_CONFIG = {"mode": "batch", "speech_region": "westus", "speech_api_key": "unit-key",
                 "speech_voice": "en-US-AvaMultilingualNeural", "speech_batch_poll_seconds": 0}
_RESULT_URL = "https://blob.unit/results.zip?sas=token"
_SUCCEEDED = {"status": "Succeeded", "outputs": {"result": _RESULT_URL}, "properties": {"durationInMilliseconds": 61234}}
_RESULTS = _results_zip({"summary.json": '{"results": [{"audioFileName": "0001.mp3"}]}', "0001.mp3": b"ID3batch-audio"})


def test_azure_speech_auto_mode_uses_batch_voice_for_long_scripts(tmp_path, monkeypatch):
    import json
    from app import tts_azure_speech

    api = _FakeBatchApi([("GET", _not_found()), ("PUT", {"status": "NotStarted"}), ("GET", {"status": "Running"}),
                         ("GET", _SUCCEEDED), ("GET", _RESULTS), ("DELETE", b"")])
    monkeypatch.setattr(tts_azure_speech, "urlopen", api)
    monkeypatch.setattr(tts_azure_speech, "_load_speechsdk", lambda: pytest.fail("batch mode loaded the SDK"))
    output = tmp_path / "audio.mp3"

    meta = tts_azure_speech.synthesize_text_to_mp3("First paragraph.\n\nSecond & last.", output, {
        **_BATCH_CONFIG, "mode": "auto", "speech_sync_max_minutes": 0.001,
        "speech_voice": "en-US-Ava:DragonHDLatestNeural", "speech_batch_voice": "en-US-AvaMultilingualNeural",
    })

    assert output.read_bytes() == b"ID3batch-audio"
    assert not output.with_suffix(".mp3.tmp").exists()
    assert meta == {"provider": "azure_speech", "voice": "en-US-AvaMultilingualNeural", "voice_id": "en-US-AvaMultilingualNeural",
                    "model": "speech_batch", "segment_count": 1, "bytes": len(b"ID3batch-audio"), "path": str(output),
                    "duration_seconds": 61.234}
    job_url = api.requests[0].full_url
    assert job_url.startswith("https://westus.api.cognitive.microsoft.com/texttospeech/batchsyntheses/pod-")
    assert job_url.endswith("?api-version=2024-04-01")
    assert all(request.full_url == job_url for request in api.requests if request.full_url != _RESULT_URL)
    speech_requests = [request for request in api.requests if request.full_url == job_url]
    assert all(request.get_header("Ocp-apim-subscription-key") == "unit-key" for request in speech_requests)
    assert api.requests[4].full_url == _RESULT_URL
    assert api.requests[4].get_header("Ocp-apim-subscription-key") is None
    assert json.loads(api.requests[1].data) == {
        "inputKind": "SSML",
        "inputs": [{"content": tts_azure_speech.build_ssml(["First paragraph.", "Second & last."], "en-US-AvaMultilingualNeural")}],
        "properties": {"outputFormat": "audio-24khz-96kbitrate-mono-mp3"},
    }


@pytest.mark.parametrize("existing,expected_methods", [
    ({"status": "Running"}, ["GET", "GET", "GET", "DELETE"]),
    ({"status": "Failed"}, ["GET", "DELETE", "PUT", "GET", "DELETE"]),
])
def test_azure_speech_batch_resumes_existing_job_and_replaces_failed_one(tmp_path, monkeypatch, existing, expected_methods):
    from app import tts_azure_speech

    responses = [("GET", existing)]
    if existing["status"] == "Failed":
        responses += [("DELETE", b""), ("PUT", _SUCCEEDED)]
    else:
        responses += [("GET", _SUCCEEDED)]
    api = _FakeBatchApi(responses + [("GET", _RESULTS), ("DELETE", b"")])
    monkeypatch.setattr(tts_azure_speech, "urlopen", api)

    tts_azure_speech.synthesize_text_to_mp3("Hello.", tmp_path / "audio.mp3", _BATCH_CONFIG)

    assert [request.get_method() for request in api.requests] == expected_methods
    assert len({request.full_url for request in api.requests if request.full_url != _RESULT_URL}) == 1


def test_azure_speech_batch_job_id_is_stable_per_request(tmp_path, monkeypatch):
    from app import tts_azure_speech

    def job_url(text, output_format="audio-24khz-96kbitrate-mono-mp3"):
        api = _FakeBatchApi([("GET", _SUCCEEDED), ("GET", _RESULTS), ("DELETE", b"")])
        monkeypatch.setattr(tts_azure_speech, "urlopen", api)
        tts_azure_speech.synthesize_text_to_mp3(text, tmp_path / "audio.mp3", {**_BATCH_CONFIG, "speech_output_format": output_format})
        return api.requests[0].full_url

    assert job_url("Hello.") == job_url("Hello.")
    assert job_url("Hello.") != job_url("Goodbye.")
    assert job_url("Hello.") != job_url("Hello.", "audio-48khz-192kbitrate-mono-mp3")


@pytest.mark.parametrize("overrides,responses,message", [
    ({"speech_voice": "en-US-Ava:DragonHDLatestNeural"}, [], "HD voices only support real-time synthesis"),
    ({}, [("GET", _not_found()), ("PUT", {"status": "Running"}), ("GET", {"status": "Failed", "properties": {"error": {"code": "InvalidSsml", "message": "bad voice"}}})],
     "failed: InvalidSsml bad voice"),
    ({"speech_batch_timeout_minutes": 0}, [("GET", _not_found()), ("PUT", {"status": "Running"})], "did not finish within speech_batch_timeout_minutes=0"),
    ({}, [("GET", {"status": "Running"}), ("GET", b"")], "disappeared"),
    ({}, [("GET", {"status": "Succeeded"})], "without a result URL"),
    ({}, [("GET", _SUCCEEDED), ("GET", _results_zip({"0001.debug.json": "{}"}))], "did not contain an audio file"),
    ({}, [("GET", _SUCCEEDED), ("GET", b"not a zip")], "not a ZIP archive"),
    ({}, [("GET", _SUCCEEDED), ("GET", _results_zip({"0001.mp3": b""}))], "returned an empty audio file"),
    ({}, [("GET", _SUCCEEDED), ("GET", _http_error(403, b"expired"))], "Downloading Azure Speech batch job pod-\\w+ results failed"),
    ({}, [("GET", _url_error())], "batch GET request failed: dns down"),
    ({}, [("GET", _not_found()), ("PUT", {"status": "Failed"})], "job pod-\\w+ failed$"),
    ({}, [("GET", _not_found()), ("PUT", {"status": "Failed", "error": "quota exceeded"})], "failed: quota exceeded"),
])
def test_azure_speech_batch_failures_do_not_write_audio(tmp_path, monkeypatch, overrides, responses, message):
    from app import tts_azure_speech

    monkeypatch.setattr(tts_azure_speech, "urlopen", _FakeBatchApi(responses))
    output = tmp_path / "audio.mp3"
    with pytest.raises(RuntimeError, match=message):
        tts_azure_speech.synthesize_text_to_mp3("Hello.", output, {**_BATCH_CONFIG, **overrides})
    assert not output.exists()


def test_azure_speech_batch_reports_http_errors(tmp_path, monkeypatch):
    import io
    from urllib.error import HTTPError
    from app import tts_azure_speech

    error = HTTPError("https://unit", 400, "Bad Request", {}, io.BytesIO(b'{"error": {"message": "The inputs is required."}}'))
    monkeypatch.setattr(tts_azure_speech, "urlopen", _FakeBatchApi([("GET", _not_found()), ("PUT", error)]))
    with pytest.raises(RuntimeError, match="batch PUT failed with HTTP 400: .*inputs is required"):
        tts_azure_speech.synthesize_text_to_mp3("Hello.", tmp_path / "audio.mp3", _BATCH_CONFIG)

def test_azure_speech_batch_keeps_audio_when_job_cleanup_fails(tmp_path, monkeypatch, caplog):
    from app import tts_azure_speech

    api = _FakeBatchApi([("GET", _SUCCEEDED), ("GET", _RESULTS), ("DELETE", _http_error(500, b"busy"))])
    monkeypatch.setattr(tts_azure_speech, "urlopen", api)
    output = tmp_path / "audio.mp3"

    meta = tts_azure_speech.synthesize_text_to_mp3("Hello.", output, _BATCH_CONFIG)

    assert output.read_bytes() == b"ID3batch-audio"
    assert meta["duration_seconds"] == 61.234
    assert "Could not delete Azure Speech batch job" in caplog.text