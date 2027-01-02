# Local Run and Review Environment

How agents run the app during work and leave it running for review.

## End-of-task review (Docker `test` instance)

When leaving the app running at the end of a task (such as Step 4 of `/pk-work-issues`), deploy the pushed branch to the local Docker `test` instance instead of launching a detached local `python scripts/run_app.py` process.

### Steps

1. Push the branch to `origin` first (`build-local.ps1` builds from GitHub `origin`, not the local working tree).
2. Build the local image tag and deploy it to `test` (PowerShell):

   ```powershell
   $tag = C:\apps\_tools\build-local.ps1 -App pod -Ref <branch> | Select-Object -Last 1
   C:\apps\_tools\deploy.ps1 -App pod -Instance test -Tag $tag
   ```

3. Run `deploy.ps1` directly without piping into `Select-Object -First`: piping stops the script early and skips both the readiness wait and `deployments.log`.
4. Confirm readiness: `deploy.ps1` backs up `C:\apps\pod\test\runtime`, starts the container, waits for HTTP `200` on `http://127.0.0.1:6002/`, and prints the rollback command (`& 'C:\apps\_tools\deploy.ps1' -App pod -Instance test -Tag <previousTag>`).

Done when: `deploy.ps1` exits `0` with `OK: http://127.0.0.1:6002/ answers 200.`, and the final report includes:

- Web UI URL: `http://127.0.0.1:6002`
- MCP endpoint: `http://127.0.0.1:6004/mcp`
- Deployed image tag (`sha-<7>`)
- Exact rollback command printed by `deploy.ps1`
- Stop command: `docker compose --project-directory C:\apps\pod\test stop`

### Guardrails

- Target `-Instance test` only. Leave `prod` (`C:\apps\pod\prod`, ports `6001`/`6003`) untouched.
- Verify readiness with read-only `GET` requests only. `pod/test` uses `app_hosted` with `auto_publish: false` and `deploy_enabled: false` (it never deploys to Azure), but it holds real LLM and TTS API keys, so submitting topics spends API credits.
- When `C:\apps\_tools\deploy.ps1` is unavailable (for example, on a machine without `C:\apps`), fall back to the isolated local run below and note the fallback in the report.

## Pre-push browser checks (isolated local run)

For browser verification before pushing (or when seeded fake fixtures are needed so real API keys and persistent `pod/test` state stay untouched):

1. Start `python scripts/run_app.py` with an isolated `POD_RUNTIME_DIR` outside the repo and free ports that avoid `6001`–`6004` (for example `POD_PORT=6005`, `POD_MCP_PORT=6015`).
2. Confirm HTTP `200` on `http://127.0.0.1:<POD_PORT>/`.
3. Exercise the UI, capture screenshots, and stop the local Python process before finishing or deploying to `pod/test`.
