## Agent skills

### Issue tracker

Issues live in GitHub Issues (`gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default five-label vocabulary (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `CONTEXT.md` + `docs/adr/` at the repo root. See `docs/agents/domain.md`.

### Local run and review environment

End-of-task review runs in the Docker `test` instance (`http://127.0.0.1:6002`), not a local `python scripts/run_app.py` process. See `docs/agents/local-run.md` before deploying for review, running a browser check, or stopping/rolling back.
