# Handoff — youtube-studio-mcp

Last updated: **2026-12-10**
Version: **0.1.0**
Status: active local MCP server for YouTube Studio workflows; **34 tools**,
**69 tests**, CI green.

## What this repository is

This is the **publishing bridge**, not the media workspace. It exposes YouTube
Data/Analytics API operations to an MCP client (OpenCode, Claude Desktop,
Cursor, etc.) through official APIs only.

- MCP server code: this repository.
- Raw footage and project renders: `/run/media/teefan/Data2/Pocket4P/` and
  `/home/teefan/Videos/`.
- Vlog-specific production instructions: the local `~/.agents/skills/` skills
  (`vlog-ffmpeg-production`, `family-vlog-voiceover`,
  `youtube-vlog-storytelling`).

Never commit tokens, client secrets, media, or rendered output here.

## Current tool surface

| Domain | Tools |
| --- | --- |
| Account | `youtube_auth_status`, `youtube_account_summary` |
| Analytics | `youtube_analytics_query`, `youtube_channel_report`, `youtube_video_report` |
| Videos | `youtube_list_videos`, `youtube_get_video`, `youtube_search_channel`, `youtube_probe_media`, `youtube_upload_video`, `youtube_upload_status`, `youtube_update_video`, `youtube_set_localizations`, `youtube_delete_video`, `youtube_set_thumbnail` |
| Comments | `youtube_list_comments`, `youtube_post_comment`, `youtube_reply_to_comment`, `youtube_moderate_comments`, `youtube_delete_comment` |
| Playlists | `youtube_list_playlists`, `youtube_list_playlist_items`, `youtube_create_playlist`, `youtube_update_playlist`, `youtube_add_to_playlist`, `youtube_update_playlist_item`, `youtube_remove_from_playlist`, `youtube_set_playlist_cover` |
| Captions | `youtube_list_captions`, `youtube_upload_caption`, `youtube_upload_captions`, `youtube_download_caption` |
| Validation | `youtube_validate_publish_package` |
| Diagnostics | `youtube_quota_usage` |

`youtube_upload_video(..., background=True)` is recommended for large 4K
masters; poll it with `youtube_upload_status`. Jobs are process-local.

## Verify

```bash
cd /home/teefan/Projects/Python/youtube-studio-mcp
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

CI runs the same lint/format/test steps in `.github/workflows/ci.yml`.

Useful local checks:

```bash
uv run ytstudio doctor --account teefan
uv run ytstudio doctor --account nhudidau
uv run ytstudio accounts --check
uv run ytstudio quota --account teefan
```

## Architecture

```text
MCP client
  → mcp_server.py (registered tool groups)
  → tools/*.py (one intent per tool)
  → AppContext (Settings + QuotaLedger + ApiClient + UploadJobManager)
  → api/client.py (official YouTube Data/Analytics clients)
  → YouTube APIs
```

Key modules:

- `config.py` — environment settings, scope profiles, privacy values.
- `auth.py` — OAuth refresh, token permissions.
- `api/client.py` — API services, retries, resumable upload, error mapping.
- `media.py` — ffprobe inspection and path validation.
- `languages.py` — BCP-47 validation and caption filename inference.
- `limits.py` — shared YouTube metadata/quota limits.
- `quota.py` — local SQLite quota ledger.
- `uploads.py` — in-process background upload jobs.
- `tools/video_metadata.py` — pure video metadata/upload-body helpers.
- `tools/validation.py` — offline publish-package checks.

## Credentials and state

- OAuth client: `~/.config/youtube-studio-mcp/client_secret.json`
- Tokens: `~/.local/state/youtube-studio-mcp/accounts/<alias>/token.json`
  (mode `600`; never print or commit)
- Quota ledger: `.../accounts/<alias>/quota.db`
- Caption exports: `.../accounts/<alias>/exports/`

Each MCP server process is pinned to one account alias via `YTSTUDIO_ACCOUNT`.
Run one server per account; do not add an account-switch tool.

Recommended MCP environment:

```jsonc
"environment": {
  "YTSTUDIO_ACCOUNT": "teefan",
  "YTSTUDIO_ALLOWED_MEDIA_ROOTS": "/run/media/teefan/Data2/Pocket4P:/home/teefan/Videos"
}
```

## Safety invariants

- Uploads default to `private`; `public` requires `confirm_public=True`.
- `made_for_kids` is required by the tool schema.
- Status-changing updates must pass `contains_synthetic_media=True|False`.
- Thumbnail setting waits for processing to succeed (critical for Shorts).
- Deletes and irreversible moderation require `confirm=True`.
- `YTSTUDIO_READ_ONLY=1` refuses writes at the API boundary.
- Caption downloads are confined to the state export directory.
- `YTSTUDIO_ALLOWED_MEDIA_ROOTS` should be set in real deployments.
- Streamable HTTP has no built-in auth; keep it loopback or behind a proxy.
- Only official APIs are used; never add private Studio endpoint automation.

## Known limitations

- Background upload jobs and resumable session URIs are lost on server restart.
- The following remain manual in Studio: A/B thumbnails, pinned comments,
  end screens, Shorts "Related video"/Shorts Series, community posts,
  auto-dubbing, localized thumbnails, monetization settings.
- Comment listing and caption/playlist writes require the `manage` profile
  (`youtube.force-ssl`).
- Analytics can lag 48–72 hours and low-volume videos may fall below reporting
  thresholds.
- The quota ledger is a local estimate, not project-wide truth.
- `pyright` is not in CI; a manual run still reports external stub noise from
  `google-auth`, `googleapiclient`, and MCP `ToolAnnotations` aliases.

## Backlog / next

1. Cross-restart upload resume or a `ytstudio upload` CLI for long masters.
2. Optional Reporting API bulk exports, channel branding/watermark, Live
   Streaming, bulk CSV metadata updates.
3. Optional analytics cache with incremental sync and weekly review prompts.
4. Optional pyright/mypy setup with third-party stubs and a narrowed config.
5. Optional split of `tests/test_tools.py` by domain if it grows further.

Do not add a generic `youtube_api_call` proxy tool or browser automation.

## Recent milestones

- Initial MCP scaffold with OAuth, quota ledger, videos/analytics/comments.
- CI with uv, ruff, and pytest.
- Sprint 1: comment moderation fix, comment filter validation, UTF-16 limits,
  explicit `made_for_kids`, disclosure protection, retry policy, thumbnail gate.
- Sprint 2: trilingual localizations, batch captions, playlist series/cover,
  top-level comments, processing visibility.
- Sprint 3: background uploads, publish-package validator, playback-location
  and previous-period analytics, recording dates.
- Audit cleanup: shared limits, `video_metadata` extraction, stricter lint,
  consistent `limit` naming, local-only annotations, dead-code removal.

## Docs map

- `README.md` — setup, tool reference, safety, configuration.
- `docs/DESIGN.md` — architecture, capability map, roadmap, open questions.
- `docs/HANDOFF.md` — this snapshot and next steps.
- `AGENTS.md` — commands and guardrails for future coding sessions.

When adding/removing a tool, update:

1. the tool module and `mcp_server.py` registration,
2. `README.md` tool tables and count,
3. `docs/DESIGN.md` tool count/architecture if needed,
4. `tests/test_tools.py` `EXPECTED_TOOLS` (and the docs-sync test),
5. this handoff.
