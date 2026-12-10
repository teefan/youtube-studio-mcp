# Project agent notes

Read [`docs/HANDOFF.md`](docs/HANDOFF.md) first for current state and next steps.

## Verify changes

```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

## Guardrails

- Keep tool names, README tables, DESIGN counts, and `EXPECTED_TOOLS` in sync.
- Never commit `client_secret.json`, OAuth tokens, `.env`, media, or renders.
- This repo is the publishing bridge; production media belongs outside it.
- Only official YouTube APIs. Do not add private Studio endpoint or browser
  automation.
- Preserve the safety invariants: private-by-default uploads, explicit
  `made_for_kids`, explicit `contains_synthetic_media` on status updates,
  `confirm=True` for destructive actions, and `YTSTUDIO_READ_ONLY`.
- Public docs must stay generic; do not add personal media or credentials.
