# youtube-studio-mcp

[![CI](https://github.com/teefan/youtube-studio-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/teefan/youtube-studio-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that gives an LLM a YouTube
Studio-style control surface: channel analytics, video and Shorts uploads,
metadata edits, thumbnails, captions, comments, playlists, and quota
diagnostics.

It uses **only official Google APIs**:

- [YouTube Data API v3](https://developers.google.com/youtube/v3)
- [YouTube Analytics API v2](https://developers.google.com/youtube/analytics)
- YouTube Reporting API (roadmap)

> "YouTube Studio API" is not a single public API. Studio is a web app with
> private internal endpoints; this project deliberately does not scrape or
> reverse-engineer them. See the capability map for what the public APIs expose.

## Status

Early `0.1.0` scaffold, already usable end-to-end over MCP stdio:

- OAuth desktop flow with mode-600 token storage
- multi-account aliases, one MCP server per channel
- 34 MCP tools with read/write/destructive annotations
- resumable uploads with a private-by-default safety rule
- trilingual localizations and batch caption upload
- background 4K upload jobs and a local publish-package validator
- channel/video analytics with Shorts-feed breakdowns and period comparisons
- comments, playlist series operations, captions
- local quota ledger and `doctor` CLI
- 69 tests, ruff lint/format, and CI (`.github/workflows/ci.yml`)

As with any code that can publish or delete, review the tool list and start in
read-only mode until you trust the setup.

## Quick start

### 1. Prerequisites

- Python 3.11+ (3.12 recommended), [uv](https://docs.astral.sh/uv/)
- A Google account with a YouTube channel
- `ffprobe` (optional, for duration/aspect/Shorts detection)

### 2. Create Google OAuth credentials

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create or
   select a project.
2. **APIs & Services → Library**, enable:
   - **YouTube Data API v3**
   - **YouTube Analytics API**
   - **YouTube Reporting API** (optional, for future bulk reports)
3. **APIs & Services → OAuth consent screen**:
   - User type: **External** (or Internal for Google Workspace)
   - Fill in app name, support email, developer contact
   - Add your Google account under **Test users**
   - You can add the scopes later; the auth flow requests them
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Desktop app**
   - Download the JSON
5. Save it as:

   ```bash
   mkdir -p ~/.config/youtube-studio-mcp
   mv ~/Downloads/client_secret_*.json ~/.config/youtube-studio-mcp/client_secret.json
   chmod 600 ~/.config/youtube-studio-mcp/client_secret.json
   ```

> **Testing-mode caveat:** while the OAuth consent screen is in *Testing*,
> Google expires refresh tokens after 7 days. Either re-run `ytstudio auth`
> weekly or publish the app (sensitive-scope verification may be required).

### 3. Install and authorize

Each channel gets an **account alias**. The alias scopes its token, quota
ledger, and caption exports:

```bash
cd /home/teefan/Projects/Python/youtube-studio-mcp
uv sync
uv run ytstudio auth --account teefan
uv run ytstudio auth --account nhudidau   # repeat for another channel
uv run ytstudio accounts --check          # show aliases + actual channels
uv run ytstudio doctor --account teefan   # per-account health check
```

During Google's consent flow, pick the channel/brand account you want that
alias to control. `channels.list(mine=true)` only sees the channel selected at
authorization; it does not enumerate every channel you manage.

Tokens are written to
`~/.local/state/youtube-studio-mcp/accounts/<alias>/token.json` with mode `600`.
They contain refresh tokens; never commit or share them. A single account alias
controls exactly one channel at a time.

Scope profiles can be chosen per account:

| Profile  | Scopes                                                | Use                                       |
| -------- | ----------------------------------------------------- | ----------------------------------------- |
| `read`   | `youtube.readonly`, `yt-analytics.readonly`           | analytics/reporting agents                |
| `upload` | `youtube.upload`, `youtube.readonly`, analytics read  | upload-only agents                        |
| `manage` | `youtube.force-ssl`, analytics read + monetary read   | full Studio-like control (default)        |

To force a profile: `uv run ytstudio auth --account teefan --scopes read`.

Comments, caption uploads, playlist edits, and video localizations require the
`manage` profile (`youtube.force-ssl`); the `read` profile is for analytics and
read-only video metadata.

Headless/remote machine:

```bash
# On the server:
uv run ytstudio auth --account teefan --no-browser --port 8765
# On your laptop, forward the callback port first:
ssh -L 8765:127.0.0.1:8765 user@server
# Open the URL printed by the server in your laptop browser.
```

### 4. Wire it into your MCP client

Each account runs as its own MCP server. The client names (for example
`youtube-teefan`) become tool namespaces, so uploads cannot accidentally land on
the wrong channel.

OpenCode (`~/.config/opencode/opencode.jsonc`):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "youtube-teefan": {
      "type": "local",
      "command": [
        "/home/teefan/Projects/Python/youtube-studio-mcp/.venv/bin/ytstudio",
        "mcp"
      ],
      "environment": {
        "YTSTUDIO_ACCOUNT": "teefan"
      },
      "enabled": true
    },
    "youtube-nhudidau": {
      "type": "local",
      "command": [
        "/home/teefan/Projects/Python/youtube-studio-mcp/.venv/bin/ytstudio",
        "mcp"
      ],
      "environment": {
        "YTSTUDIO_ACCOUNT": "nhudidau"
      },
      "enabled": true
    }
  }
}
```

Claude Desktop (`~/.config/Claude/claude_desktop_config.json`) or Cursor
(`.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "youtube-teefan": {
      "command": "/home/teefan/Projects/Python/youtube-studio-mcp/.venv/bin/ytstudio",
      "args": ["mcp"],
      "env": {
        "YTSTUDIO_ACCOUNT": "teefan"
      }
    }
  }
}
```

For a shared/remote client, run streamable HTTP:

```bash
uv run ytstudio mcp --account teefan --transport streamable-http --port 8820
# endpoint: http://127.0.0.1:8820/mcp
```

The HTTP transport has no built-in authentication. Keep it on loopback or put
it behind an authenticated reverse proxy.

### Multiple accounts

- `ytstudio accounts` lists local aliases; `--check` calls the API and shows the
  actual channel behind each token.
- `ytstudio accounts --adopt <alias>` moves an old single-account
  `state_dir/token.json` into `accounts/<alias>/token.json`.
- Each alias has its own token, quota ledger, and caption export directory.
- Run **one MCP server per account** (as in the OpenCode example). Tool names are
  namespaced by server, e.g. `youtube-teefan` vs `youtube-nhudidau`.
- Re-authorizing the **same** alias is hot-reloaded by a running server. Changing
  `YTSTUDIO_ACCOUNT` (or adding a new server entry) requires a client restart.
- There is no single tool that switches accounts mid-conversation; the account is
  fixed by the server process. This is deliberate, to avoid uploads to the wrong
  channel.

## Tools

`R` = read-only, `W` = write, `D` = destructive (requires `confirm=True`).

### Channel and analytics

| Tool | | What it does |
| --- | --- | --- |
| `youtube_auth_status` | R | Local client-secret/token/scope diagnostics; no API call |
| `youtube_account_summary` | R | Channel ID, handle, subscribers, total views, uploads playlist |
| `youtube_channel_report` | R | Studio-style totals, daily trend, top videos, traffic sources, Shorts/watch playback locations, previous-period comparison, optional revenue |
| `youtube_video_report` | R | Per-video totals, daily trend, traffic sources, retention, Shorts/watch playback locations |
| `youtube_analytics_query` | R | Arbitrary Analytics API metrics/dimensions/filters/dates |

### Videos and Shorts

| Tool | | What it does |
| --- | --- | --- |
| `youtube_list_videos` | R | Recent uploads via the uploads playlist (quota-cheap) |
| `youtube_get_video` | R | Full snippet, statistics, status, thumbnails, localizations, processing/failure details |
| `youtube_search_channel` | R | Search your channel's videos (uses the scarce search bucket) |
| `youtube_probe_media` | R | ffprobe facts + Shorts hint before uploading |
| `youtube_validate_publish_package` | R | Local preflight for titles, chapters, thumbnail aspects, captions and localizations |
| `youtube_upload_video` | W | Resumable upload; videos and Shorts; private by default; scheduling; localizations; recording date; `background=True` for 4K jobs; requires explicit `made_for_kids` |
| `youtube_upload_status` | R | Progress/result for background upload jobs; jobs are process-local |
| `youtube_update_video` | W | Patch metadata without clearing untouched fields; default/audio language; recording date |
| `youtube_set_localizations` | W | Add/merge translated titles and descriptions without dropping other languages |
| `youtube_set_thumbnail` | W | Set a custom thumbnail (JPG/PNG, ≤2 MiB); refuses while the video is processing |
| `youtube_delete_video` | D | Permanent deletion, preview unless `confirm=True` |

### Comments

| Tool | | What it does |
| --- | --- | --- |
| `youtube_list_comments` | R | Channel-wide or per-video threads, with replies; filters by `published` or `heldForReview` only |
| `youtube_post_comment` | W | Post a top-level comment (for a pinned question; pinning is manual) |
| `youtube_reply_to_comment` | W | Reply as the channel |
| `youtube_moderate_comments` | D | `published`, `heldForReview`, `rejected`; rejection is irreversible and needs `confirm=True` |
| `youtube_delete_comment` | D | Permanent deletion, preview unless `confirm=True` |

YouTube cannot list rejected comments through `commentThreads.list`; use Studio
for those. `likelySpam` is deprecated and returns an empty list.

### Playlists and captions

| Tool | | What it does |
| --- | --- | --- |
| `youtube_list_playlists` | R | Playlists with privacy and item counts |
| `youtube_list_playlist_items` | R | Videos in playlist order, with positions and item IDs |
| `youtube_create_playlist` | W | Create a private/unlisted/public playlist |
| `youtube_update_playlist` | W | Update title/description/privacy without clearing other fields |
| `youtube_add_to_playlist` | W | Add a video, optionally at a position, with a note |
| `youtube_update_playlist_item` | W | Reorder an item or update its note while preserving the other |
| `youtube_remove_from_playlist` | W | Remove every occurrence of a video |
| `youtube_set_playlist_cover` | W | Set a square 1:1 custom playlist cover |
| `youtube_list_captions` | R | Caption tracks and draft status |
| `youtube_upload_caption` | W | Upload SRT/VTT/SBV for one language |
| `youtube_upload_captions` | W | Batch-upload .vi_VN/.en_US/.zh_TW tracks with automatic language mapping |
| `youtube_download_caption` | W | Download a track into the local exports directory (writes a local file) |

### Diagnostics

| Tool | | What it does |
| --- | --- | --- |
| `youtube_quota_usage` | R | Today's locally recorded quota usage for this account (estimate) |

## Safety model

- **Private by default.** YouTube's `videos.insert` API defaults to `public` if
  `privacyStatus` is omitted. This server always sets it explicitly and defaults
  to `private`. Making a video public requires `confirm_public=True`.
- **Explicit audience declaration.** `made_for_kids` is required for uploads;
  the server refuses to guess a legal COPPA declaration. Pass `True` or `False`
  deliberately for every video.
- **AI/synthetic disclosure protection.** Set `contains_synthetic_media=True`
  when narration uses a cloned or synthetic voice. Because YouTube does not
  return this write-only field, `youtube_update_video` requires it explicitly
  whenever status fields change, so the disclosure decision is always visible.
- **Thumbnail processing gate.** If YouTube is still processing a video,
  `youtube_set_thumbnail` refuses and asks you to wait. This matters most for
  Shorts, where an early thumbnail can be silently ignored.
- **Two-step irreversible actions.** `youtube_delete_video`,
  `youtube_delete_comment`, and a rejected comment moderation return an error or
  preview unless called with `confirm=True`. API deletion is permanent, and a
  rejected comment cannot be published again.
- **Read-only mode.** `YTSTUDIO_READ_ONLY=1` refuses all write API calls, even if
  a tool is invoked. Use it for analytics-only agents.
- **Path allowlist.** `YTSTUDIO_ALLOWED_MEDIA_ROOTS` restricts which local files
  can be uploaded or read. Caption downloads always land in the server's state
  directory, never in an arbitrary path.
- **Account isolation.** Each MCP server process is pinned to one account alias;
  there is no mid-conversation account switch. This prevents a thumbnail or
  caption from being applied to the wrong channel after an ambiguous request.
- **Secrets.** Tokens are mode `600`; tokens and client secrets are never logged.
  `youtube_auth_status` reports paths/scopes, not secret values.
- **Stdout discipline.** In stdio mode, all logs go to stderr so JSON-RPC is
  never corrupted.

## Quota model

YouTube Data API v3 quota (current public docs):

- Most reads: 1 unit each
- Writes: 50 units each
- `search.list`: separate 100 calls/day bucket
- `videos.insert`: separate 100 uploads/day bucket
- Other calls: 10,000 units/day

The server records every call in
`~/.local/state/youtube-studio-mcp/accounts/<alias>/quota.db`
and exposes `youtube_quota_usage`. Google does not expose remaining quota, so
this is a per-account, per-machine estimate that resets at midnight Pacific Time.
Remember that YouTube quota belongs to the Google Cloud project: all aliases
using the same OAuth client share it, so sum the ledgers for a rough total.

Practical rules:

- Prefer `youtube_list_videos` over repeated `youtube_search_channel`.
- Avoid polling `youtube_get_video` in a tight loop while a video processes.
- Analytics API calls have their own quota and are tracked separately.

## CLI

```bash
uv run ytstudio auth --account ALIAS [--scopes read|upload|manage] [--no-browser] [--port N]
uv run ytstudio accounts [--check | --adopt ALIAS]
uv run ytstudio status --account ALIAS
uv run ytstudio doctor --account ALIAS
uv run ytstudio quota --account ALIAS
uv run ytstudio mcp --account ALIAS [--transport stdio|streamable-http] [--host H] [--port P] [--path /mcp]
```

`--account` overrides `YTSTUDIO_ACCOUNT`. If neither is set, the legacy
`<state>/token.json` is used.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `YTSTUDIO_ACCOUNT` | unset | Account alias; runs one channel per server process |
| `YTSTUDIO_CLIENT_SECRETS` | `~/.config/youtube-studio-mcp/client_secret.json` | OAuth desktop client JSON |
| `YTSTUDIO_CONFIG_DIR` | `$XDG_CONFIG_HOME/youtube-studio-mcp` | Config directory |
| `YTSTUDIO_STATE_DIR` | `$XDG_STATE_HOME/youtube-studio-mcp` | Accounts, quota DBs, caption exports |
| `YTSTUDIO_TOKEN_FILE` | `<account>/token.json` or `<state>/token.json` | Override token path |
| `YTSTUDIO_SCOPES` | `manage` | Scope profile |
| `YTSTUDIO_READ_ONLY` | `0` | Refuse writes |
| `YTSTUDIO_DEFAULT_PRIVACY` | `private` | Upload default (`private`, `unlisted`, `public`) |
| `YTSTUDIO_CATEGORY_ID` | `22` | Default category (22 = People & Blogs) |
| `YTSTUDIO_MAX_UPLOAD_BYTES` | 256 GiB | Local upload size ceiling |
| `YTSTUDIO_ALLOWED_MEDIA_ROOTS` | unset | Colon-separated local path allowlist |
| `YTSTUDIO_HTTP_RETRIES` | `3` | Google client retry count |
| `YTSTUDIO_LOG_LEVEL` | `INFO` | stderr log level |

## What Studio exposes that the public APIs do not

| Studio feature | Public API status |
| --- | --- |
| Dashboard/analytics | ✅ Data Analytics API |
| Revenue reports | ✅ Analytics monetary scope (monetized channels) |
| Upload video/Shorts | ✅ `videos.insert` (Shorts are automatic for vertical/square ≤3 min) |
| Schedule publish | ✅ `status.publishAt` |
| Custom thumbnails | ✅ `thumbnails.set` (verified channel required) |
| Captions/translations | ✅ `captions.*` (single or batch upload) |
| Comments/moderation | ✅ Comments API (force-ssl scope; pinning is manual) |
| Playlists | ✅ Playlists API (items, reorder, notes, square cover) |
| Video localizations | ✅ `videos.update` / `localizations` (merge-safe) |
| Channel banner/watermark | ⚠️ banner upload API exists; not wired yet |
| Live streaming | ⚠️ Live Streaming API; roadmap |
| Bulk daily reports | ⚠️ Reporting API; roadmap |
| A/B thumbnail tests | ❌ Studio-only |
| Community posts | ❌ no public create API |
| Monetization/ad settings | ❌ Studio-only |
| Memberships, Super Thanks | ❌ no public management API |
| Copyright/Content ID, claims | ❌ partner-only APIs |
| Video editor, audio library | ❌ Studio-only |
| Studio internal endpoints | ❌ intentionally not used |

## Troubleshooting

- `no OAuth token` → `uv run ytstudio auth --account ALIAS`; verify the server's
  `YTSTUDIO_ACCOUNT` matches the alias.
- Wrong channel shown → `uv run ytstudio accounts --check`; re-run auth for that
  alias and select the target channel. A server process is pinned to one alias.
- Account changes not visible → re-authing the *same* alias hot-reloads; changing
  `YTSTUDIO_ACCOUNT` or adding a server entry needs a client restart.
- `unrecognized arguments: --account` on an old build → `uv sync` to reinstall.
- `invalid_grant` / token revoked → re-run auth; check the OAuth client still exists.
- `access_denied` → the Google account is not a test user, or the app is not verified.
- `403 forbidden` → account does not own the video, or the token lacks `manage`.
- `quotaExceeded` → daily project quota exhausted; resets midnight Pacific.
- `uploadLimitExceeded` → channel hit the daily upload limit.
- Thumbnail rejected → channel not verified, or image is not 16:9/≤2 MiB.
- Analytics empty → 48–72h lag, low-volume threshold, or wrong date range.
- Captions `403` → video not owned by the authenticated channel, or the token
  lacks the `manage`/`youtube.force-ssl` scope.
- Background upload missing after restart → jobs are process-local; re-run the
  upload. Use `background=True` and `youtube_upload_status` for long 4K masters.
- Headless auth → `--no-browser --port 8765` plus an SSH tunnel.

## Development

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

Layout:

```text
src/youtube_studio_mcp/
  auth.py            OAuth flow, token refresh, permissions
  config.py          env settings and scope profiles
  languages.py       BCP-47 validation + caption filename inference
  limits.py          shared YouTube/tool limits and quota constants
  media.py           ffprobe inspection and upload path validation
  quota.py           local quota ledger
  uploads.py         in-process background upload jobs
  api/client.py      Data/Analytics clients, resumable upload, error mapping
  tools/*.py         MCP tool groups (account, videos, validation, analytics,
                     comments, playlists, captions, diagnostics) plus pure
                     video_metadata helpers
  mcp_server.py      server assembly + stdio/streamable HTTP
  cli.py             auth/status/doctor/quota/mcp commands
```

There are no live-API tests; unit tests mock media/API inputs and exercise pure
validation/formatting logic.

## Design

See [`docs/DESIGN.md`](docs/DESIGN.md) for the capability map, architecture,
safety invariants, error model, roadmap, and open questions. For the current
snapshot, known limitations, and next steps, see
[`docs/HANDOFF.md`](docs/HANDOFF.md).
