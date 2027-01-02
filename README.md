# Prompting for Competence

Turn a one-line learning topic into a private podcast episode you can listen to on your commute.

Submit a topic in a small web UI; a background worker researches it with web search, writes a narration script, synthesizes audio, and publishes it to an RSS feed your podcast app can subscribe to. Each topic can produce a short **Overview** and a longer **Deep Dive**.

Built on Flask with file-backed state — no database, no queue broker. Bring your own Azure OpenAI / Azure Speech or ElevenLabs keys.

> **Trusted networks only.** The app has no authentication or CSRF protection, so it listens on `127.0.0.1` by default and is supported only on localhost or a private network you trust. See [Network exposure](#network-exposure) and [SECURITY.md](SECURITY.md).

## Current implementation status

Implemented:
- topic queue and recent-topic UI with inline research/script previews, audio playback, and stage-level regeneration
- research generation with Azure OpenAI / Azure Foundry Responses API plus web search
- script generation from prompt templates
- MP3 synthesis with Azure Speech, real-time for short scripts and batch synthesis for long ones
- MP3 synthesis with ElevenLabs
- publish bundle rebuilds under the runtime directory
- optional Azure Static Website upload with stale-file cleanup scoped to a configured prefix
- read-only HTTP and MCP APIs for browsing topics and retrieving generated research and script Markdown

Not implemented yet:
- Azure OpenAI TTS (`tts.provider: azure_openai`)

## Repository layout

- `app/` - Flask app, worker, pipeline stages, templates, and static assets
- `config/` - seed configuration copied into the runtime directory on first startup, plus the prompt templates the app reads directly
- `docs/architecture.md` - how the pipeline, state model, and publishing actually work
- `scripts/run_app.py` - Waitress entrypoint; also serves the MCP endpoint for agents (see [Queueing topics and reading artifacts (MCP and HTTP API)](#queueing-topics-and-reading-artifacts-mcp-and-http-api))
- `tests/` - automated tests for the pipeline, UI, feed generation, and Azure publishing logic
- `runtime/` - live mutable app state when running locally or in Docker; ignored by git

## Unit coverage

CI requires **100% line coverage** independently for all Python application/startup sources and all browser JavaScript sources. Unit tests use temporary runtime files and fake service boundaries; loopback HTTP integration tests run separately and do not count toward coverage. See [CONTRIBUTING.md](CONTRIBUTING.md) for setup, exact commands, and report locations.


## Runtime model

The app keeps a clear split between committed seed files and live mutable runtime files.

Committed seed files:
- `config/podcast.yaml`

Live runtime files after startup:
- `runtime/config/podcast.yaml`
- `runtime/data/topics.sqlite3` - topic state, a SQLite database created on startup
- `runtime/generated/`
- `runtime/publish/`

On first startup, a missing `runtime/config/podcast.yaml` is seeded from `config/`.
After that, change the files under `runtime/` for the active environment.

Older versions kept topic state in `runtime/data/topics.yaml`. On the first start without a database, the app imports that file and renames it to `topics.yaml.imported`. Back up `runtime/data/` before upgrading. If the import fails, the app logs a warning and starts with an empty database, and the YAML stays in place.

With Docker, only processes inside the container may open the database. Don't open `runtime/data/topics.sqlite3` with a Windows or macOS tool while the container runs, because SQLite's locking doesn't work across the Docker VM boundary. Inspect it from inside the container instead:

```bash
docker exec -it <container> python -m sqlite3 /data/data/topics.sqlite3
```

Prompt templates are not seeded. The app reads them from `config/prompts/` (inside the image when running in Docker), so prompt changes arrive with each deploy.

## Publishing modes

The publishing behavior is controlled in `runtime/config/podcast.yaml`.

### App-hosted preview

Use one of these targets:
- `app_hosted`
- `local_app`
- `preview_app`

In this mode the app serves:
- `/feed.xml`
- `/audio/<file>`
- `/images/<file>`

This is the simplest local-preview setup, and it is the default in the seed config.

### Azure Static Website export and deploy

Use one of these targets:
- `azure_static`
- `local_export`
- `export_bundle`
- `manual_export`

In these modes the app rebuilds a publish bundle under `runtime/publish/current/`.
If `publishing.deploy_enabled: true`, it also uploads that bundle to Azure Blob Storage static website hosting.
The feed and its audio links use `publishing.public_base_url`, and the UI's feed link points there too.

Important:
- cost and public effects differ by step. Generating an episode always spends your Azure OpenAI and speech or ElevenLabs credits. Publishing makes it visible in the feed, and with `deploy_enabled: true` it uploads to Azure Storage
- the seed config is safe by default: `auto_publish: false` and `deploy_enabled: false`, with the app-hosted target
- `publishing.auto_publish: true` means a generated episode will immediately enter the publishing step
- with `publishing.auto_publish: false`, a generated variant waits in the `generated` state. Expand the topic card to inspect research notes, read the script, listen via the inline audio player, optionally regenerate script or audio without redoing research, and click Publish when ready
- regenerating a variant that is already in the feed asks for confirmation, follows `publishing.auto_publish`, and writes a versioned audio filename (`-r2.mp3`, `-r3.mp3`, ...) so immutable-cached static hosts and podcast clients pick up the replaced audio
- if `publishing.target` is `azure_static` and `publishing.deploy_enabled` is true, the app needs `AZURE_STORAGE_CONNECTION_STRING`
- deploying **deletes** remote files under `publishing.azure_path_prefix` that are not part of the current bundle, so the published site matches local state — always set a prefix, and never point it at a container holding unrelated content
- for local-only work, the easiest path is to switch to an app-hosted target or set `publishing.deploy_enabled: false`

## Configuration

Main runtime config:
- `runtime/config/podcast.yaml`

Main sections in that file:
- `podcast` - title, base URL, artwork metadata
- `research` - endpoint, model, API key env var, search behavior
- `script` - endpoint, model, target lengths, prompt behavior
- `tts` - provider and provider-specific settings
- `publishing` - app-hosted vs Azure export/deploy behavior
- `ui` - recent topic list size

### Azure Speech modes

`tts.mode` controls how `tts.provider: azure_speech` synthesizes audio:
- `sync` - real-time synthesis through the Speech SDK. Scripts estimated longer than `speech_sync_max_minutes` are rejected, because the real-time API caps output at 10 minutes.
- `batch` - always uses the batch synthesis REST API, which has no 10-minute cap.
- `auto` (default) - real-time up to `speech_sync_max_minutes`, batch above it.

HD voices (`...:DragonHD...`) only work in real time. When `speech_voice` is an HD voice, set `speech_batch_voice` to a standard neural voice for long episodes, for example `en-US-AvaMultilingualNeural`. `speech_batch_poll_seconds` and `speech_batch_timeout_minutes` control how the worker waits for a batch job. If the wait times out, retrying the episode resumes the same job instead of starting a new one.

Prompt templates are read from `config/prompts/`:
- `listener_profile.txt` - one shared description of the listener, inserted into every stage prompt as `{listener_profile}`
- `framings.yaml` - the framings offered on the submit form (see below)
- `research_prompt.txt`
- `script_overview_prompt.txt`
- `script_deep_dive_prompt.txt`

To use your own prompts, copy that folder and point `POD_PROMPTS_DIR` at the copy, or override a single file with `POD_RESEARCH_PROMPT_PATH`, `POD_SCRIPT_OVERVIEW_PROMPT_PATH`, or `POD_SCRIPT_DEEP_DIVE_PROMPT_PATH`. Prompt copies left in `runtime/config/prompts/` by older versions are ignored, and startup logs a warning when it finds them.

The optional **Additional instructions** text on the submit form is stored as `user_inputs.instructions` and inserted into both the research and script prompts as `{instructions_block}`.

The optional **Period** (start and end date) is stored as `period`; on the form an empty end defaults to today, while `create_topic()` (and so the MCP tool) requires both dates. It is inserted into the same prompts as `{period_block}`, for example "Cover developments from 2026-12-09 to 2026-12-16." The block is empty without a period. The period also shows in the topic details and the feed item description, not in the episode title. The optional **Reference** (`external_ref`) is an idempotency key: submitting a reference that already exists creates nothing and returns the existing topic, even when that topic failed (use Retry) or was unpublished.

The **Framing** dropdown picks the angle a topic is covered from. The shipped framings are:
- **Software engineering** (default) - mechanisms, tradeoffs, failure modes, and production realities
- **General** - a well-read generalist's explanation for topics outside software
- **News report** - developments from the 14 days before the topic was submitted, unless the prompt names another period. The overview covers the headlines and the deep dive goes through each story in detail. Episode titles include the submission date.

Each framing in `framings.yaml` has an `id`, a `label`, a `research` block and a `script` block, and optionally `dated_titles: true`. Exactly one framing has `default: true`. The blocks are inserted into the prompts under `LENS: {framing_label}` as `{framing_research}` and `{framing_script}`, and may use `{topic_prompt}` and `{topic_date}`. A topic stores the framing id, so renaming or removing a framing makes its old topics fail on retry with an "Unknown framing" error. The app refuses to start when the catalog is invalid.

## Environment variables

Copy `.env.example` to `.env` and fill in only what you actually use:

| Variable | Needed when |
|---|---|
| `AZURE_OPENAI_API_KEY` | always — research and script generation |
| `AZURE_SPEECH_KEY` | `tts.provider: azure_speech` |
| `ELEVENLABS_API_KEY` | `tts.provider: elevenlabs` |
| `AZURE_STORAGE_CONNECTION_STRING` | `publishing.target: azure_static` with `deploy_enabled: true` |
| `POD_HOST` | optional, address the app binds to. Defaults to `127.0.0.1`. The Docker image sets `0.0.0.0` inside the container |
| `POD_PORT` | optional, defaults to `6001` |
| `POD_MCP_PORT` | optional, port of the MCP endpoint for agents. Defaults to `6011` |
| `POD_BIND_ADDRESS` | optional, Docker only. Host address the port is published on. Defaults to `127.0.0.1` |
| `POD_DB_PATH` | optional, topic database file. Defaults to `<runtime>/data/topics.sqlite3` |

The research and script stages also support endpoint/model fallbacks from environment variables if they are not set in YAML:
- `AZURE_OPENAI_ENDPOINT`
- `AZURE_OPENAI_DEPLOYMENT`
- `AZURE_OPENAI_MODEL`

## Running with Docker

1. Copy `.env.example` to `.env`
2. Fill in the environment variables you need
3. Review `config/podcast.yaml` before first start if you want different defaults
4. Start the app:

```bash
docker compose up --build app
```

The app listens on port `6001`, published on the host's `127.0.0.1` only. The [MCP endpoint](#queueing-topics-and-reading-artifacts-mcp-and-http-api) listens on port `6011`, also on `127.0.0.1` only.
With Docker, `./runtime` on the host is mounted as `/data` in the container.

Open:
- `http://127.0.0.1:6001`

### Published images

CI publishes an image to GitHub Container Registry after the tests pass on every push to `main`:

- `ghcr.io/vatioz/pod_prompting-for-competence:main` - the latest `main`
- `ghcr.io/vatioz/pod_prompting-for-competence:sha-<7-char commit>` - one tag per commit, for pinned deployments and rollback

To run a published image instead of building, point a compose file at the image and keep the same environment variables, ports, and `/data` volume as `compose.yaml`. Pull requests are tested but not published.

## Queueing topics and reading artifacts (MCP and HTTP API)

An MCP client, such as an agent started by Orca, can queue topics and inspect generated research or scripts without the web form. The app serves an MCP endpoint (Streamable HTTP) at `http://127.0.0.1:6011/mcp` with four tools:

- `submit_topic(prompt, period, variants?, instructions?, framing?, external_ref?)` - `period` is required, as `{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}`. `variants` is a list of `overview` and `deep_dive`, defaulting to `["overview"]`. The other arguments match the web form. It returns `{"topic_id", "status"}` once the topic is stored; it does not wait for the episode. Invalid arguments come back as a tool error with the same message the form shows.
- `list_topics(limit?, framing?, status?, query?, external_ref?, include_deleted?)` - lists stored topic summaries (newest first) with stage statuses, `audio_revision`, and artifact availability flags.
- `get_topic(topic_id?, external_ref?)` - returns the summary for one topic by `topic_id` or `external_ref`.
- `get_artifact(topic_id, artifact, variant?)` - returns the generated Markdown content for `artifact="research"` or `artifact="script"` (with `variant="overview"` or `"deep_dive"`).

The same read-only metadata and artifacts are available over HTTP on the web app port (`POD_PORT`, default `6001`):

- `GET /api/topics` — JSON list of topics (supports `limit`, `framing`, `status`, `q`, `external_ref`, `include_deleted`)
- `GET /api/topics/<topic_id>` — JSON summary for one topic
- `GET /api/topics/<topic_id>/research` — raw Markdown (`text/markdown`), or JSON when `?format=json` / `Accept: application/json`
- `GET /api/topics/<topic_id>/variants/<variant>/script` — raw Markdown (`text/markdown`), or JSON when `?format=json` / `Accept: application/json`

The endpoint runs inside the app process, so the app must be running. A new topic wakes the worker right away, as a form submit does. Set the port with `POD_MCP_PORT` (default `6011`). It binds to the same address as the app (`POD_HOST`), and with Docker `compose.yaml` publishes it on the host's `127.0.0.1` only. It accepts only requests whose `Host` and `Origin` headers name `127.0.0.1`, `localhost` or `[::1]`.

Register it in the agent's MCP client config by URL:

```json
{
  "mcpServers": {
    "prompting-for-competence": {
      "type": "http",
      "url": "http://127.0.0.1:6011/mcp"
    }
  }
}
```

Use the host port your instance publishes. The endpoint is stateless, so an app restart doesn't break the agent's connection. Pass `external_ref` from scheduled jobs, for example `weekly-ai-news-2026-W50`, so a retried call can't queue the same episode twice.

## Network exposure

The supported deployment is **localhost or a trusted private network**. The app has no login and no CSRF protection, and it is not meant to be reachable from the internet. Anyone who can reach the port can queue topics that spend your model and speech credits, retry failed work, and unpublish episodes, which changes the public feed.

Defaults follow from that:
- running `python scripts/run_app.py` binds to `127.0.0.1`
- `compose.yaml` publishes port 6001 on the host's `127.0.0.1`. Inside the container the app binds `0.0.0.0`, which is how Docker's port mapping reaches it, so the published address is what decides exposure
- `compose.yaml` publishes the MCP port 6011 on `127.0.0.1` whatever `POD_BIND_ADDRESS` says

To reach the app from another device on a trusted network, opt in explicitly:
- without Docker, set `POD_HOST` to the machine's private address
- with Docker, set `POD_BIND_ADDRESS` in `.env` to the host's private address, for example `POD_BIND_ADDRESS=192.168.1.20`

Don't use `0.0.0.0`, and don't forward the port from your router. If you need remote access, put the app behind a VPN or an authenticating reverse proxy that you run yourself.

## Running without Docker

### Linux or macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scripts/run_app.py
```

### Windows PowerShell

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts\run_app.py
```

## Development notes

- `runtime/`, generated outputs, and secrets in `.env` are intentionally not committed
- if you change seed defaults in `config/podcast.yaml`, existing runtime files are not overwritten automatically; prompt changes under `config/prompts/` take effect on the next start
- `config/research-profile.md` and `config/script-guidance.md` are reference notes, not read by the app; the live prompts are under `config/prompts/`
- see [docs/architecture.md](docs/architecture.md) for the pipeline, state model, and deploy guardrails
- see [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request

## Tests

Install the dev dependencies, then run the suite:

```bash
pip install -r requirements-dev.txt
PYTHONPATH=. pytest
```

On Windows PowerShell:

```powershell
pip install -r requirements-dev.txt
$env:PYTHONPATH="."; pytest
```

The tests stub every external service, so they need no API keys and make no network calls.

## License

[MIT](LICENSE)
