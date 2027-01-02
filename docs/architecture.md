# Architecture

This document describes how the app is actually built today. For setup and usage, see the [README](../README.md).

## Overview

A single Flask process serves the web UI and podcast feed, and runs an in-process background worker thread that turns queued topics into published episodes. All state lives on disk under a runtime directory: topic state in one SQLite file, configuration in YAML, and generated artifacts as Markdown and audio files. There is no database server, queue broker, or separate worker service.

```
submit topic  ->  research  ->  script  ->  TTS  ->  publish
   (web UI)      (Azure       (Azure     (Azure    (feed +
                  Foundry      Foundry    Speech    audio
                  + web        Responses  or        bundle)
                  search)      API)       ElevenLabs)
```

## Process model

`create_app()` in `app/app.py` does the following on startup:

1. `ensure_runtime_dirs()` creates the runtime tree and seeds a missing `podcast.yaml` from `config/`
2. `init_db()` creates or migrates the topic database and imports a legacy `topics.yaml` once (see [State and storage](#state-and-storage))
3. loads `runtime/config/podcast.yaml` merged over `DEFAULT_CONFIG` in `app/config.py`
4. constructs and starts the worker thread
5. rebuilds publish outputs so a feed exists immediately

The worker (`app/worker.py`) runs as a daemon thread. It polls every `worker.poll_seconds` and is woken immediately by an event after submit, retry, or a publish request. It processes one topic per iteration and loops without sleeping while work remains.

Work means a topic or enabled variant in `queued` or `processing`, or a `generated` variant that should be published. A generated variant counts only when `publishing.auto_publish` is true or its publish stage is `requested`. With auto-publish off, the Publish button on the variant card posts to `/topics/<id>/variants/<name>/publish`, which sets that status and wakes the worker. Failed variants are not work. They wait until Retry queues them again. A topic whose research failed is not work either, even though its variants are still queued, until Retry queues the research again.

Run exactly one app process per runtime directory, because it runs the only worker. Two workers would claim the same queued topic. See [Concurrent writes](#concurrent-writes).

### MCP server

`app/mcp_server.py` defines an MCP server (official MCP Python SDK) with four tools: `submit_topic` for queueing work, plus read-only `list_topics`, `get_topic`, and `get_artifact` backed by `app/artifacts.py` so agents can inspect prior research notes and scripts. `scripts/run_app.py` serves it in the app process over Streamable HTTP at `/mcp` on `POD_MCP_PORT`, next to Waitress. The SDK's HTTP transport is ASGI, so it runs on uvicorn in a daemon thread (`pod-mcp`). It is stateless with JSON responses, so an app restart doesn't leave an agent holding a dead session. `submit_topic` calls `create_topic()` directly, so it validates input exactly like the web form, except that `period` is required. After storing a topic it wakes the worker. Validation errors go back to the caller as tool errors. The endpoint has no authentication; it accepts only loopback `Host` and `Origin` headers, and `compose.yaml` publishes its port on `127.0.0.1` only.

## Pipeline stages

Each topic has one research artifact and up to two variants (`overview`, `deep_dive`). Each variant runs through script, audio, and publish stages independently.

| Stage | Module | Output | Notes |
|---|---|---|---|
| Research | `app/research.py` | `runtime/generated/research/<stem>.md` | Once per topic, shared by both variants |
| Script | `app/script_writer.py` | `runtime/generated/scripts/<stem>.md` | Per variant |
| Audio | `app/tts_dispatch.py` | `runtime/generated/audio/<stem>.mp3` | Per variant |
| Publish | `app/publisher.py` | feed + bundle | Per variant, then feed rebuild |

### Research

Calls the Azure OpenAI / Azure Foundry **Responses API** (`POST <endpoint>/responses`) with a `web_search` tool. The prompt comes from `config/prompts/research_prompt.txt`.

The result is validated before being accepted — it must exceed `research.minimum_characters` and contain all of these headings:

`## Topic Statement`, `## Key Concepts`, `## Why It Matters`, `## Examples`, `## Caveats / Debates`, `## Glossary`, `## Source Notes`, `## Unresolved Questions`

The headings are deliberately neutral so they fit topics outside software engineering. The feed reads `## Topic Statement` and `## Source Notes`, so those two names must stay stable.

URLs from web search calls and `url_citation` annotations are collected and rewritten into the `## Source Notes` section, so citations reflect what the model actually retrieved rather than what it claimed.

`research.allowed_domains` and `research.blocked_domains` are passed through as search tool filters.

### Script

Also uses the Responses API, with the research Markdown as input and a variant-specific prompt (`script_overview_prompt.txt` or `script_deep_dive_prompt.txt`). Output is validated to start with a Markdown title, exceed a minimum length, and contain multiple paragraphs.

Every stage prompt gets the same shared placeholders from `shared_prompt_values()` in `app/prompt_loader.py`: `{topic_prompt}`, `{topic_date}`, `{listener_profile}` (from `config/prompts/listener_profile.txt`), `{instructions_block}`, `{period_block}`, and the topic's framing as `{framing_label}`, `{framing_research}`, and `{framing_script}`. The optional per-topic instructions entered in the UI are stored as `user_inputs.instructions` and reach both research and script. Topics saved before this change stored them as `user_inputs.script_steering`; storage normalization moves that value to `instructions`.

Framings come from `config/prompts/framings.yaml`, loaded and validated by `app/framings.py`. A topic stores the chosen id in `user_inputs.framing`; topics saved before framings existed have an empty value and use the default framing. The framing blocks are rendered with `{topic_prompt}` and `{topic_date}` (the local date the topic was submitted) before they are inserted, because the model does not know today's date. An id that is not in the catalog raises an error, so the research or script stage fails with a message listing the available ids. The UI and the feed show the raw id instead of failing. When a framing sets `dated_titles`, `topic_variant_title()` adds the submission date to episode titles. The topic card and the RSS item description show the framing label.

### Audio

`app/tts_dispatch.py` selects a provider from `tts.provider`:

- `azure_speech` — `app/tts_azure_speech.py`, uses the Azure Speech SDK for real-time synthesis and the batch synthesis REST API for long scripts
- `elevenlabs` — `app/tts_elevenlabs.py`, uses the ElevenLabs HTTP API
- `azure_openai` — **not implemented**, raises at dispatch time

Any other value raises `Unsupported tts.provider`.

Before synthesis, `spoken_text_from_markdown()` in `app/script_writer.py` turns the script into narration text. It drops all headings, including the generated episode title, along with HTML comments, horizontal rules, code fences, and images. It strips list markers, blockquotes, emphasis, inline code, and link syntax but keeps their text. Paragraphs stay separated by blank lines. Azure Speech receives SSML with one `<p>` element per paragraph, which standard, DragonHD, and DragonHD Omni voices all support. ElevenLabs receives the paragraphs separated by blank lines, because `<break>` tags don't work on Eleven v3 and v4.

Real-time Azure synthesis stops at 10 minutes of audio, so `tts.mode` picks the API. `sync` uses the SDK and rejects scripts estimated longer than `speech_sync_max_minutes`. `batch` always uses batch synthesis. `auto`, the default, uses the SDK up to that limit and batch synthesis above it. HD voices can't be used in batch synthesis, so batch jobs use `speech_batch_voice` when it is set and refuse to run with an HD voice. The batch flow:

- The job ID is a hash of the SSML and output format. If a retry or restart sends the same script again, it finds the existing job and waits on it instead of paying for a second synthesis. A failed job with that ID is deleted and resubmitted.
- The worker thread polls the job every `speech_batch_poll_seconds` until it succeeds, fails, or exceeds `speech_batch_timeout_minutes`. No state lock is held while it waits.
- The result ZIP is downloaded from its SAS URL without the Speech key. The audio file is extracted and written atomically, then the job is deleted. The reported `duration_seconds` comes from the job's `durationInMilliseconds`.

### Publish

`app/publisher.py` supports two families of targets:

**App-hosted** (`app_hosted`, `local_app`, `preview_app`) — the Flask app serves `/feed.xml`, `/audio/<file>`, and `/images/<file>` directly. Variants reach status `published`.

**Export** (`azure_static`, `local_export`, `export_bundle`, `manual_export`) — a self-contained bundle is rebuilt from scratch at `runtime/publish/current/` containing `feed.xml`, `audio/`, and `images/`. Variants reach status `exported`.

When the target is `azure_static` **and** `publishing.deploy_enabled` is true, the bundle is uploaded by `app/azure_static_uploader.py` to Blob Storage static website hosting.

The publish bundle is deleted and rebuilt on every publish. It is derived state — the source of truth is the topic database (`runtime/data/topics.sqlite3`) plus the generated artifacts.

### Feed contents

`app/feedgen.py` builds the RSS feed. Feed, audio, and artwork URLs share one base. Export targets use `publishing.public_base_url` and fall back to `podcast.base_url` when it is empty. App-hosted targets use `podcast.base_url`. `public_feed_url()` in `app/publisher.py` returns the same feed URL, and the UI links to it.

Each item's `<description>` is HTML. It starts with the variant and topic prompt, adds the research artifact's `## Topic Statement` as plain text capped at 600 characters, then lists up to 10 deduplicated http(s) links from `## Source Notes`. Without a research artifact, only the prompt line remains. The generator writes `<itunes:duration>` only when the audio stage has a provider-reported `duration_seconds`, which today means Azure batch synthesis. It never estimates a duration. It XML-escapes text and attribute values and drops characters that XML 1.0 does not allow.

## Azure static deploy safety

`app/azure_static_uploader.py` has guardrails worth knowing about, because it deletes remote blobs:

- **Root delete guard** — stale-file cleanup at the root of `$web` is refused unless `publishing.azure_allow_root_delete` is explicitly set. Normally you set `publishing.azure_path_prefix` so deletion is scoped to that prefix.
- **Prefix/URL consistency** — `publishing.public_base_url` must end with the same path as `azure_path_prefix`, so generated feed URLs cannot silently point somewhere other than where files were uploaded.
- **Cache headers** — `feed.xml` is uploaded `no-cache, no-store, must-revalidate`; MP3s get `max-age=31536000, immutable`. Each variant tracks `audio_revision` (initial files use `<stem>.mp3`, regenerated audio writes `<stem>-r2.mp3`, `<stem>-r3.mp3`, ...), so replaced episodes get new immutable URLs and stale-file cleanup removes old revisions on deploy.

Credentials come only from a connection string in the env var named by `publishing.azure_connection_string_env`. Any `azure_credential_mode` other than `connection_string` is rejected.

## State and storage

`runtime/data/topics.sqlite3` (`POD_DB_PATH`) is the single source of truth for topic state. `app/storage.py` owns it and uses the stdlib `sqlite3` module.

The database has one `topics` table. `id`, `episode_number` (unique), `status`, `deleted`, `created_at`, `updated_at`, and `external_ref` are real columns. `external_ref` is nullable and has a partial unique index (`WHERE external_ref IS NOT NULL`), added by migration 2. `create_topic()` looks it up inside its write transaction and returns the existing topic instead of inserting, so concurrent or retried callers get one topic. Everything else is one JSON document in the `body` column, including `period` (`{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}` or null). Nothing queries inside the stage dicts, and their shape changes with providers, so a field moves to its own column only when a query needs it. Readers get the same topic dicts as before: `load_state()` returns a read-only snapshot in creation order, and `get_topic()` and `list_topics()` return single topics or pages.

The schema version is `PRAGMA user_version`. `_MIGRATIONS` in `app/storage.py` holds one function per version step; add new steps at the end. Only the app runs them, through `init_db()` at startup. Any other process that opens the database fails with a clear error if the file is missing or at another version.

When the database does not exist yet and `runtime/data/topics.yaml` (`POD_TOPICS_PATH`) does, `init_db()` imports it in one transaction. The import runs the full legacy normalization, including episode numbers inferred from artifact names, then renames the file to `topics.yaml.imported` so it is never imported again. If the import fails, the app logs a warning, starts with an empty database, and leaves the YAML in place for manual recovery.

Only processes on the same OS kernel may open the database. SQLite's WAL mode relies on shared memory and file locks that do not work between Windows and the Docker Desktop VM. With Docker, every process that touches the database runs inside the container. Never open the live file from a Windows tool through the bind mount. To inspect it, run `docker exec -it <container> python -m sqlite3 /data/data/topics.sqlite3`.

Each topic holds `id`, `slug`, `prompt`, `status`, `deleted`, timestamps, `last_error`, `user_inputs`, `period`, `external_ref`, a `research` stage dict, and a `variants` dict. Each variant holds `enabled`, `status`, and separate `script`, `audio`, and `publish` stage dicts, each with its own `status` and `error`.

Stage statuses: `queued`, `processing`, `done`, `failed`. The publish stage can also be `requested`, set by the Publish button when auto-publish is off.
Variant statuses: `queued`, `processing`, `generated`, `exported`, `published`, `failed`, `disabled`.

Topic status is derived from its variants via `recompute_topic_status()` rather than being set independently.

### Concurrent writes

Waitress request threads, the MCP server thread, and the worker thread all write the same database. Every write goes through `create_topic()` or `update_topic()` in `app/storage.py`, each in its own `BEGIN IMMEDIATE` transaction on a connection in WAL mode. SQLite lets one writer in at a time; the others wait up to `BUSY_TIMEOUT_SECONDS` (30 s) instead of overwriting each other. `create_topic()` assigns the next episode number inside its insert transaction, and the unique column backs that up. `update_topic()` reads, changes, and saves one row in one transaction, and changes `updated_at` only on that topic. If the updater raises, the transaction rolls back.

The write transaction is never held during Foundry, speech, or Blob Storage calls. The worker saves before and after each stage, not during it. Publishing marks the variant's publish stage `processing`, rebuilds and deploys the bundle from a snapshot, then saves only that variant's outcome. A topic submitted during a slow upload survives.

New code that changes topic state should do the same: call `update_topic()` with a function that only edits the topic dict, and make network calls between updates. The updater must not write topics itself; a second write from inside it waits on its own transaction until the busy timeout fails it.

### Resumability and stage regeneration

Stage state is what makes retry and stage regeneration cheap. On retry, the worker checks whether each stage is already `done` **and** its artifact still exists on disk; if so, that stage is skipped. A failed TTS call therefore does not re-run research or script generation, and does not re-spend tokens.

`regenerate_variant_stage()` in `app/storage.py` uses the same mechanism for a single variant without touching its sibling variant:

- `stage="audio"` resets `audio` and `publish` to `queued` and clears audio metadata while keeping `research` and `script` intact.
- `stage="script"` resets `script`, `audio`, and `publish` to `queued` and clears script/audio metadata while keeping `research` intact.
- When the variant already produced audio or was published, `audio_revision` increments so the new MP3 uses a fresh filename (`-r2.mp3`, `-r3.mp3`, ...) instead of colliding with immutable caches.
- After regeneration finishes, publishing follows `publishing.auto_publish`: automatic republish when enabled, or waiting in `generated` for manual Publish when disabled (while immediately rebuilding the feed so a previously published variant leaves the public feed until re-approved).

## Configuration

`DEFAULT_CONFIG` in `app/config.py` is the base. `runtime/config/podcast.yaml` is deep-merged over it, then normalized (URLs stripped of trailing slashes, booleans coerced, path prefixes cleaned).

`config/podcast.yaml` is copied into `runtime/` **only when the destination does not exist**. Editing the seed file never overwrites live runtime state. Topic state is not seeded; `init_db()` creates an empty database.

Prompt templates are not seeded. `PROMPTS_DIR` defaults to `config/prompts/` in the app, so prompt changes ship with the code. `POD_PROMPTS_DIR` or the per-file `POD_*_PROMPT_PATH` variables point the app at custom prompts. Older versions copied prompts into `runtime/config/prompts/`; those copies are ignored, and `ensure_runtime_dirs()` logs a warning when it finds them.

Endpoint and model settings fall back to `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_DEPLOYMENT`, and `AZURE_OPENAI_MODEL` when absent from YAML. API keys are read only from environment variables — the env var *names* are configured in YAML, never the values.

`config/research-profile.md` and `config/script-guidance.md` are human-authored reference notes describing editorial intent. They are not read by application code; the live prompts are the files under `config/prompts/`.

## Web UI and HTTP API

Server-rendered Jinja templates with a small amount of vanilla JS. `app/static/app.js` polls `GET /ui/topics` on an interval and swaps in a re-rendered `_topics_list.html` fragment, so the topic list updates without a full page reload. Polling pauses automatically while an inline `<audio>` preview is playing (forced refreshes on form submission still run), and open topic cards and lazy-loaded research/script previews stay open across refreshes. Regenerating a variant that is already in the feed prompts for confirmation via `data-confirm`.

Requests carrying `X-Requested-With: XMLHttpRequest` get `204`/`422` responses instead of redirects, which lets submit, retry, publish, and stage regeneration work without navigation.

| Route | Purpose |
|---|---|
| `GET /` | Main UI |
| `GET /ui/topics` | Topic list fragment for polling |
| `POST /submit` | Queue a topic |
| `POST /topics/<id>/retry` | Reset failed stages and re-run |
| `POST /topics/<id>/unpublish` | Mark deleted and rebuild the feed |
| `POST /topics/<id>/variants/<name>/publish` | Queue a generated variant for publishing (manual-publish mode) |
| `POST /topics/<id>/variants/<name>/regenerate/<stage>` | Re-queue `script` (script + audio) or `audio` (audio only) for one variant |
| `GET /topics/<id>/variants/<name>/audio` | Stream a variant's generated MP3 for in-UI review |
| `GET /api/topics` | Read-only JSON topic summaries with filters (`limit`, `framing`, `status`, `q`, `external_ref`, `include_deleted`) |
| `GET /api/topics/<id>` | Read-only JSON summary for one topic |
| `GET /api/topics/<id>/research` | Read-only research Markdown (`text/markdown`, or JSON with `?format=json` / `Accept: application/json`) |
| `GET /api/topics/<id>/variants/<name>/script` | Read-only variant script Markdown (`text/markdown`, or JSON with `?format=json` / `Accept: application/json`) |
| `GET /feed.xml` | RSS feed |
| `GET /audio/<file>` | Generated MP3 |
| `GET /images/<file>` | Show artwork |

There is **no authentication or CSRF protection on any route**, by design. The app is supported on localhost or a trusted private network only, and binds `127.0.0.1` by default. See [SECURITY.md](../SECURITY.md).

## Testing

`tests/` covers the pipeline stages, cross-process storage writes and the YAML import, feed generation, retry semantics, publishing targets, the Azure uploader guardrails, and the web UI. External services are stubbed — the suite makes no network calls and needs no API keys.
