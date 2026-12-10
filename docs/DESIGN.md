# Design — youtube-studio-mcp

Status: **v0.1, core and vlog-packaging workflows working**.
Last updated: **2026-12-10**. For the current snapshot, limitations, and next
steps, see [`HANDOFF.md`](HANDOFF.md). This document covers what the project is,
what it deliberately is not, and how the pieces fit as the tool surface evolves.

## 1. Problem

The user wants an LLM to help run a YouTube channel the way YouTube Studio does:
read analytics, upload videos/Shorts, edit metadata, set thumbnails, manage
captions/comments/playlists, and hand back a clear picture of what happened.

There is no public "YouTube Studio API". Studio is a web application over
private endpoints, and automating those endpoints is brittle and likely against
the YouTube Terms of Service. Google instead publishes several official APIs
that together cover most Studio workflows. This project is a **safe, LLM-shaped
facade over those official APIs**.

## 2. Goals and non-goals

### Goals

- Cover the common daily channel-operator loop:
  upload → thumbnail → captions → schedule/publish → comments → analytics.
- Make tools self-describing and safe for an LLM to chain without guessing IDs
  or accidentally publishing/deleting.
- Work in OpenCode, Claude Desktop, Cursor, or any MCP client over stdio or
  streamable HTTP.
- Keep OAuth, quota, and error handling out of the LLM's context except for
  actionable summaries.
- Prefer one clean tool per user intent over one tool per REST endpoint.

### Non-goals

- Scraping or reverse-engineering YouTube Studio's private API.
- Bypassing quotas, upload limits, verification, or monetization eligibility.
- A web UI or multi-user SaaS (v0.1 is a local, single-operator server).
- Content ID / CMS partner workflows.
- Storing channel analytics in a warehouse (a future phase may add caching).
- Replacing a human's final review before publishing.

## 3. Capability map

| Studio capability | Official API | v0.1 |
| --- | --- | --- |
| Channel identity and public stats | Data API `channels.list` | ✅ |
| Dashboard totals, daily trend, top videos, traffic | Analytics `reports.query` | ✅ |
| Per-video analytics and retention | Analytics `reports.query` | ✅ |
| Revenue (monetized channels) | Analytics monetary metrics | ✅ via custom query / optional report |
| List/search own videos | Data `playlistItems.list`, `search.list` | ✅ |
| Upload video or Short | Data `videos.insert` | ✅ |
| Schedule a publish | Data `videos.update` / `videos.insert` (`publishAt`) | ✅ |
| Edit metadata | Data `videos.update` | ✅ read-modify-write patch |
| Custom thumbnail | Data `thumbnails.set` | ✅ |
| Captions/subtitles | Data `captions.*` | ✅ list/upload/batch/download |
| Comments/replies/moderation | Data `commentThreads.*`, `comments.*` | ✅ list/post/reply/moderate/delete |
| Playlists | Data `playlists.*`, `playlistItems.*`, `playlistImages.*` | ✅ list/update/create/add/reorder/notes/remove/cover |
| Video localizations | Data `videos.update` / `localizations` | ✅ merge-safe titles/descriptions |
| Quota visibility | Google does not expose it | ⚠️ local estimate |
| Channel banner/watermark | Data `channelBanners.insert`, `watermarks.*` | ❌ phase 3 |
| Live streaming | Live Streaming API | ❌ phase 2 |
| Bulk daily reports | Reporting API | ❌ phase 2 |
| A/B thumbnail tests | Studio-only | ❌ impossible officially |
| Community posts | No public create API | ❌ impossible officially |
| Monetization/ad settings | Studio-only | ❌ impossible officially |
| Memberships / Super Thanks | No public management API | ❌ impossible officially |
| Copyright/Content ID | Partner-only | ❌ out of scope |
| Video editor / audio library | Studio-only | ❌ impossible officially |

Where an official API does not exist, the correct product answer is "do it
manually in Studio", not "automate the private endpoint."

## 4. Architecture

```text
MCP client (OpenCode / Claude / Cursor)
            │  stdio or streamable HTTP
            ▼
   mcp_server.build_server()
            │
            ├── tools/account.py      identity + auth status
            ├── tools/analytics.py    channel/video/custom reports
            ├── tools/videos.py       list/get/upload/update/delete/thumb,
            │                         localizations
            ├── tools/video_metadata.py  pure metadata/upload-body helpers
            ├── tools/comments.py     list/post/reply/moderate/delete
            ├── tools/playlists.py    list/update/create/add/reorder/cover
            ├── tools/captions.py     list/upload/batch/download
            ├── tools/validation.py   local publish-package preflight
            └── tools/diagnostics.py  local quota ledger
            │
            ▼
   AppContext(settings, ledger, ApiClient, uploads)
            │
            ├── auth.py               OAuth refresh, token persistence
            ├── api/client.py         googleapiclient services + retries
            ├── languages.py          BCP-47 validation + filename mapping
            ├── limits.py             shared metadata/quota limits
            ├── media.py              ffprobe + path validation
            ├── quota.py              SQLite call ledger
            └── uploads.py            in-process background upload jobs
            │
            ▼
 YouTube Data API v3 · YouTube Analytics API v2
```

Why a thin `ApiClient` instead of one wrapper class per resource?

- The Google client already models resources; duplicating it adds drift.
- Tools need cross-resource chains (e.g. top-video analytics → titles).
- A single `execute()` choke point is where quota recording, read-only
  enforcement, and HTTP-error translation live.

## 5. Authentication and scopes

### Flow

- OAuth 2.0 **installed app** flow with a loopback callback.
- Each channel is assigned an **account alias**. Tokens live at
  `~/.local/state/youtube-studio-mcp/accounts/<alias>/token.json`, mode 600,
  parent directories mode 700. The legacy `state_dir/token.json` is still read
  when no alias is configured; `ytstudio accounts --adopt <alias>` migrates it.
- One MCP server process handles one alias. The account is fixed at process
  start (`YTSTUDIO_ACCOUNT` or `--account`), which prevents an LLM from silently
  switching channels between an upload and its thumbnail.
- Re-authorizing the **same** alias is hot-reloaded: `ApiClient` watches the
  token file signature and rebuilds its Google clients when the file changes.
  Changing the alias/env requires a client restart.
- Default scope profile `manage`:
  - `youtube.force-ssl` — videos, comments, captions, playlists, thumbnails
  - `yt-analytics.readonly` — analytics
  - `yt-analytics-monetary.readonly` — revenue metrics
- Refresh happens lazily on first API use; the refreshed token is atomically
  rewritten.
- No secrets are ever logged; `youtube_auth_status` reports paths, scopes, and
  expiry only.

### Why profiles instead of per-tool scopes

Google's consent screen is opaque and per-tool incremental authorization is
confusing. Three profiles cover the real deployments:

- `read` — analytics/reporting agents that must not be able to write.
- `upload` — minimal upload automation (can upload and set thumbnails).
- `manage` — full operator (default). Comments, caption uploads, playlist
  edits, and localizations require this profile's `youtube.force-ssl` scope.

`YTSTUDIO_READ_ONLY=1` is a second, local enforcement layer independent of the
token's scopes. It refuses any API method whose quota cost is a write (50 units)
or `videos.insert`, even if the tool is invoked.

### Testing-mode token lifetime

If the OAuth consent screen is in *Testing*, Google expires refresh tokens after
7 days. This is a Google policy, not a server bug. Options:

1. Re-run `ytstudio auth` weekly (simplest for personal use).
2. Publish the app (sensitive-scope verification may be required).
3. Use an Internal app in a Google Workspace organization.

## 6. Tool surface and semantics

v0.1 registers 34 tools. Design rules:

- **One intent per tool.** `youtube_upload_video` handles both videos and
  Shorts because YouTube's API does the same; the file's duration/aspect decides
  the feed, not a parameter.
- **Read tools are cheap and composable.** Uploads are listed via the uploads
  playlist, not `search.list`, so routine browsing does not burn the 100/day
  search bucket.
- **Writes are explicit.** Uploads default private, public changes require
  `confirm_public=True`, deletion requires `confirm=True`.
- **Patch, don't replace.** `videos.update` is dangerous because omitted fields
  reset; `youtube_update_video` reads the current resource, preserves writable
  fields, and only includes the `status` part when status changes. Playlist
  updates and localization updates use the same read-merge-write pattern.
- **Return text an LLM can use.** Markdown tables with IDs/URLs; descriptions
  truncated with an explicit marker; errors begin with `ERROR:` and include a
  hint.

Tool annotations use MCP `readOnlyHint`/`destructiveHint` so hosts can warn or
gate calls. `guarded()` converts expected failures into readable tool output
instead of raw tracebacks.

### Upload semantics

- YouTube's API defaults `privacyStatus` to `public` when omitted — a footgun.
  The server always sets it, defaulting to `private`.
- `made_for_kids` is required, not defaulted: it is a legal audience
  declaration. The server refuses uploads that do not state it.
- `contains_synthetic_media` is accepted on upload. Because the API does not
  return it, `youtube_update_video` requires an explicit value whenever status
  fields change; this makes the AI/synthetic disclosure decision visible.
- `youtube_set_thumbnail` checks `processingDetails.processingStatus` first and
  refuses while processing, because YouTube may silently ignore an early
  thumbnail for a Short.
- Resumable upload, 8 MiB chunks, progress logged to stderr every ~10%.
- `status.uploadStatus` is returned immediately; processing can take minutes.
  The LLM is told to poll `youtube_get_video`, not to block the upload call.
- Shorts are not an API flag. Square/vertical files up to 3 minutes are treated
  as Shorts by YouTube. `youtube_probe_media` gives a pre-upload hint; the
  upload result repeats it.
- Scheduling uses `publishAt` with `privacyStatus=private`; timezone is required
  and normalized to UTC.
- Altered/synthetic content disclosure is supported via
  `contains_synthetic_media` (the API's write-only `status.containsSyntheticMedia`).
- Localizations can be attached at upload (requires `default_language`) or
  merged later with `youtube_set_localizations`. The update path reads existing
  translations first and sends the complete map, because `videos.update` would
  otherwise drop omitted languages.
- Batch caption upload infers languages from `.vi_VN` / `.en_US` / `.zh_TW`
  filename suffixes and maps Traditional Chinese to YouTube's `zh-Hant` code.
- Large uploads can run as an in-process background job (`background=True`)
  and be polled with `youtube_upload_status`. The job exposes percent progress
  and returns the normal upload result; jobs are lost on server restart.
- `recording_date` is normalized to RFC 3339 UTC for `videos.insert/update`.
- `youtube_validate_publish_package` performs a local preflight (title UTF-16,
  description/tags, chapters, video duration, thumbnail aspect, caption
  languages, localizations) without spending API quota.

### Analytics semantics

- Channel ID is `MINE`; no extra channel lookup per query.
- Default period is the last 28 **complete** days (ending yesterday), because
  today is partial and the API lags 48–72 hours.
- `youtube_channel_report` performs four calls (totals, daily, traffic, top
  videos) plus one `videos.list` for titles. Each Analytics call has its own
  quota; the ledger counts calls, not Data API units.
- Retention is optional and failure-tolerant: some Shorts/low-view videos have
  no retention data.
- Playback locations use `insightPlaybackLocationType`, separating the Shorts
  feed from the watch page. The section is failure-tolerant.
- `compare_previous` runs the same totals query for the immediately preceding
  period and reports absolute and percentage change.
- Revenue is opt-in and failure-tolerant: it needs a monetized channel and the
  monetary scope.

## 7. Data storage

| Path | Contents | Permissions |
| --- | --- | --- |
| `$XDG_CONFIG_HOME/youtube-studio-mcp/client_secret.json` | OAuth desktop client | user-managed, 600 recommended |
| `$XDG_STATE_HOME/youtube-studio-mcp/accounts/<alias>/token.json` | access + refresh token for one channel | 600 |
| `$XDG_STATE_HOME/youtube-studio-mcp/accounts/<alias>/quota.db` | local API call ledger for that alias | user default |
| `$XDG_STATE_HOME/youtube-studio-mcp/accounts/<alias>/exports/` | downloaded captions | 700 dir |
| `$XDG_STATE_HOME/youtube-studio-mcp/token.json` | legacy single-account token (optional) | 600 |

The token and ledger are machine-local. There is no database of channel
content; YouTube remains the source of truth. This keeps personal data and
content licensing surface small. Changing an alias only changes which token is
loaded; it does not copy or cache channel content.

## 8. Quota and rate limits

Current public model (verify against Google's docs before relying on exact
numbers):

- reads: 1 unit
- writes: 50 units
- `search.list`: separate 100/day bucket
- `videos.insert`: separate 100/day bucket
- everything else: 10,000 units/day

The ledger records `(timestamp, bucket, method, units, detail)` before each
call. `youtube_quota_usage` shows today's usage since midnight
`America/Los_Angeles`. Limitations:

- One ledger per account alias, but YouTube quota belongs to the **Google Cloud
  project**, not the channel. All aliases and other tools using the same OAuth
  client share the project quota; sum the ledgers for a rough total.
- Not machine-wide; other machines and tools are invisible.
- Retries may be counted once even if Google counted multiple attempts.
- Google does not expose remaining quota, so "remaining" is an estimate.

Design choice: the ledger is advisory, never blocks calls. Blocking would be
wrong because the ledger cannot see other consumers of the same project quota.

## 9. Error model

`googleapiclient.errors.HttpError` is parsed for `status`, `reason`, and
`message`, then translated with hints:

| Reason | Hint |
| --- | --- |
| `quotaExceeded` | resets midnight PT; prefer uploads playlist over search |
| `uploadLimitExceeded` | daily channel upload limit |
| `forbidden` / `insufficientPermissions` | ownership or missing `manage` scope |
| `invalidCredentials` / `authError` | re-run auth |
| `commentsDisabled` | video has comments off |
| `processingFailure` | codec/container issue |
| `rateLimitExceeded` / 5xx | retry with backoff (client already retries) |

Tool-level validation (`ToolInputError`) happens before any API call for things
like privacy values, dates, file size/extension, comment ID lists, and missing
required fields. `guarded()` also converts local `ValueError`/`TypeError`/
`OSError` failures into readable tool output and logs unexpected exceptions
instead of leaking tracebacks. Non-idempotent inserts are sent with retries
disabled so a 5xx retry cannot duplicate a comment, playlist, or caption track.

## 10. Transports and concurrency

- **stdio** is the default and recommended path for desktop clients. It is a
  single local process; stdout is reserved for JSON-RPC, logs go to stderr.
- **One process per account.** The alias is fixed by the process environment, so
  an LLM cannot switch channels mid-task. Token files and ledgers are isolated,
  but all aliases using the same OAuth client share the project's YouTube quota.
- **streamable HTTP** is available for remote/shared clients, but v0.1 has no
  MCP-level auth. Bind to loopback or front it with an authenticated proxy.
- The MCP SDK invokes synchronous tools in worker threads. `googleapiclient`
  service objects are created once and shared; this is fine for a single
  operator, but not designed for high-concurrency multi-tenant use. A future
  version can build a service per thread or serialize API access if needed.
- Token refresh is protected by a process-wide lock and atomic file replace.

## 11. Security / threat model

Assumptions:

- The MCP client and server run as the same local user.
- Local files reachable by that user are potentially uploadable unless
  `YTSTUDIO_ALLOWED_MEDIA_ROOTS` is set.
- Prompt injection can convince an LLM to call write/destructive tools.

Mitigations:

- Private-by-default uploads; `confirm_public` gate.
- Explicit `made_for_kids` declaration on every upload (no silent default).
- Explicit `contains_synthetic_media` value on status-changing updates, so the
  write-only AI/synthetic disclosure decision is always visible.
- Thumbnail sets are refused while YouTube is still processing the video.
- Preview + `confirm=True` for permanent deletion.
- Destructive/read-only annotations for hosts that enforce them.
- `YTSTUDIO_READ_ONLY=1` local write ban.
- Media path allowlist; caption downloads confined to the state export dir.
- Tokens never printed; client secrets never read into tool output.
- No arbitrary shell execution from tool arguments (ffprobe is a fixed argv).

Residual risks:

- A user who explicitly sets `confirm_public=True` or `confirm=True` can still
  publish/delete through a confused agent. The server cannot infer intent.
- A local attacker with the same UID can read the token file. File permissions
  and full-disk encryption are the boundary.
- Streamable HTTP without a proxy exposes an unauthenticated MCP endpoint.

## 12. Testing strategy

- Unit tests for pure logic: config env parsing, scope profiles, token file
  permissions, upload body construction, publish-at/recording-date
  normalization, chapter parsing, package validation, date-range and
  previous-period resolution, analytics table/comparison formatting, quota
  mapping/ledger, media path validation, Shorts heuristics, language/caption
  filename mapping, localization merging, playlist patch builders, background
  upload job state, tool registry/annotations.
- No live API calls in tests. `pytest` and `ruff` run in GitHub Actions
  (`.github/workflows/ci.yml`) and locally.
- A manual smoke path:
  1. `ytstudio doctor`
  2. MCP client → `youtube_account_summary`
  3. `youtube_channel_report`
  4. `youtube_validate_publish_package` → `youtube_probe_media`
  5. `youtube_upload_video` (private; try `background=True` on a large file)
  6. `youtube_upload_status` → `youtube_set_thumbnail`, `youtube_upload_captions`
  7. `youtube_update_video` (description only) → verify untouched status
  8. `youtube_set_localizations` (en/zh-Hant) → verify other languages remain
  9. `youtube_quota_usage`

## 13. Roadmap

### Phase 1 — foundation (shipped)

- OAuth, token refresh, scope profiles, read-only mode
- Multi-account aliases with per-account token files, quota ledgers, and exports
- Channel/analytics reports, video list/get/upload/update/delete, thumbnail
- Comments list/post/reply/moderate/delete
- Playlists with item ordering, notes, and cover images
- Captions list/upload/batch/download, plus merge-safe video localizations
- Background upload jobs, publish-package validation, recording dates
- Shorts/watch playback-location analytics and previous-period comparisons
- stdio + streamable HTTP, CLI, tests, docs

### Phase 2 — operational depth

- YouTube Reporting API: schedule/download bulk channel and video reports
- Live Streaming API: list/create broadcasts and streams
- Channel branding: banner and watermark
- Bulk metadata updates from CSV with a dry-run preview
- Cross-restart upload resume (persist resumable session URIs; in-process
  background jobs already provide progress and survive transient HTTP errors)
- Analytics caching in SQLite with incremental sync and "what changed" reports
- Comment sentiment/topic summaries (local/LLM-side, not an API)

### Phase 3 — agent workflows

- Scheduled recurring "weekly channel review" prompt/resource
- Anomaly detection (views/watch-time drops, retention cliffs)
- Hosted mode: authenticated streamable HTTP, per-user tokens, audit log
- Optional web dashboard for reviewing pending agent actions

### Explicitly out of scope

- Private Studio endpoint automation / browser automation as a workaround for
  missing APIs. This is a policy and reliability decision.
- Content ID/CMS partner tooling.
- Monetization, ad, membership, and community-post management (no public APIs).

## 14. Open questions

1. **Tool visibility in read-only mode — open.** v0.1 keeps write tools
   registered but refuses calls. Hiding them at registration time is cleaner for
   some hosts but requires splitting each module into read/write registration.
2. **Upload resumability — partial.** Background jobs and the resumable
   protocol cover long uploads and transient HTTP errors, but a process restart
   still loses the session URI. Persisting it would make 4K resume fully
   restart-safe.
3. **Quota blocking — open.** Should the server warn/stop before the
   search/upload buckets are exhausted, knowing the ledger is incomplete?
   Probably warn, not block.
4. **Analytics caching — open.** Re-querying every report is quota-cheap but
   repetitive. A local cache with a TTL could make daily summaries faster and
   enable week-over-week comparisons.
5. **OAuth verification — known trade-off.** For personal use, Testing is fine
   but re-auth is weekly; README documents the operational trade-off.
6. **Upload defaults — resolved.** `made_for_kids` is now required, with no
   silent default, because it is a legal audience declaration. The tool docs
   and server instructions explain the choice.
7. **Account switching UX — open.** One server per alias is safe but duplicates
   the tool list in the client. A future host-side account picker or
   MCP session-scoped account selector could reduce context cost without
   allowing cross-channel mistakes.
