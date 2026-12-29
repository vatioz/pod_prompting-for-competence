# Security Policy

## Reporting a vulnerability

Please report security issues privately via [GitHub Security Advisories](https://github.com/vatioz/pod_prompting-for-competence/security/advisories/new) rather than opening a public issue.

This is a personal side project maintained on a best-effort basis. There is no SLA, but reports will be read.

## Intended deployment model

**This app has no authentication, authorization, CSRF protection, or rate limiting.** Every route, including topic submission, retry, and unpublish, is open to anyone who can reach the port.

The supported deployment is **localhost or a trusted private network**. Remote access without a separate access control layer is not supported, and the app will not gain a login. The defaults match:

- `python scripts/run_app.py` binds to `127.0.0.1` (`POD_HOST`).
- `compose.yaml` publishes port 6001 on the host's `127.0.0.1` (`POD_BIND_ADDRESS`). The container itself binds `0.0.0.0` so Docker's port mapping works, so the published address is what limits exposure.
- The MCP endpoint for agents (`POD_MCP_PORT`, 6011) has the same lack of authentication. `compose.yaml` always publishes it on `127.0.0.1`, and it rejects requests whose `Host` or `Origin` header isn't loopback, which blocks DNS rebinding from a browser.

Do not expose it directly to the internet, and do not set `POD_BIND_ADDRESS` or `POD_HOST` to `0.0.0.0`. Anyone who reaches it can spend your Azure OpenAI, Azure Speech, and ElevenLabs credits, and can trigger writes to your configured storage account.

If you need remote access, put it behind an authenticating reverse proxy, a VPN, or a tunnel with access control.

## Cost and publication effects

- Every queued topic spends model credits (research and script) and speech credits (audio), whether or not you publish it.
- The seed config ships with `publishing.auto_publish: false` and `publishing.deploy_enabled: false`. A generated episode waits for a click on Publish, and nothing is uploaded to Azure Storage.
- `auto_publish: true` publishes each episode as soon as its audio is ready. Combined with `azure_static` and `deploy_enabled: true`, every episode also uploads to Azure Storage and changes your public feed with no further approval.
- Unpublishing an episode rebuilds the feed and, when deploy is enabled, uploads again.

## Secrets

All credentials are read from environment variables. Their *names* are configured in `podcast.yaml`; their *values* must never be:

- `AZURE_OPENAI_API_KEY`
- `AZURE_SPEECH_KEY`
- `ELEVENLABS_API_KEY`
- `AZURE_STORAGE_CONNECTION_STRING`

`.env` is gitignored. Do not commit it, and do not paste real endpoints or keys into `config/podcast.yaml`, which is a committed seed file.

## Destructive publishing behavior

With `publishing.target: azure_static` and `deploy_enabled: true`, the app **deletes remote blobs** that are not part of the current bundle, so the published site matches local state.

Two guardrails exist:

- deletion at the root of `$web` is refused unless `azure_allow_root_delete` is explicitly enabled
- `public_base_url` must agree with `azure_path_prefix`

Set `publishing.azure_path_prefix` to scope the app to a subdirectory of your storage account. Do not point it at a container holding unrelated content.
