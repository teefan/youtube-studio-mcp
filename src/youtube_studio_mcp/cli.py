"""Command-line entry point: auth, accounts, MCP transports, status, doctor, quota."""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import sys
from dataclasses import replace

from youtube_studio_mcp import __version__
from youtube_studio_mcp.auth import (
    describe_auth,
    inspect_client_secrets,
    load_credentials,
    run_oauth_flow,
    token_status,
)
from youtube_studio_mcp.config import (
    SCOPE_PROFILES,
    Settings,
    get_settings,
    normalize_account,
)
from youtube_studio_mcp.errors import ConfigurationError, NotAuthenticatedError, YouTubeStudioError
from youtube_studio_mcp.formatting import table, truncate
from youtube_studio_mcp.quota import QuotaLedger, format_usage_report


def _add_account_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--account",
        metavar="ALIAS",
        default=None,
        help="local account alias (default: YTSTUDIO_ACCOUNT or the legacy token)",
    )


def _settings_for(profile: str | None = None, account: str | None = None) -> Settings:
    settings = get_settings()
    if account is not None:
        settings = replace(settings, account=account)
    if profile:
        if profile not in SCOPE_PROFILES:
            choices = ", ".join(sorted(SCOPE_PROFILES))
            raise ConfigurationError(f"unknown scope profile {profile!r}; choose one of {choices}")
        settings = replace(settings, scopes_profile=profile)
    return settings


def _auth_command(settings: Settings) -> str:
    if settings.account:
        return f"ytstudio auth --account {settings.account}"
    return "ytstudio auth"


def _print_channel(settings: Settings) -> None:
    from youtube_studio_mcp.api.client import ApiClient

    try:
        channel = ApiClient(settings, QuotaLedger(settings.quota_db_path)).my_channel(
            part="snippet,statistics"
        )
    except YouTubeStudioError as exc:
        print(f"Channel check failed: {exc}", file=sys.stderr)
        return
    snippet = channel.get("snippet", {})
    stats = channel.get("statistics", {})
    handle = snippet.get("customUrl") or "-"
    print(
        f"Channel: {snippet.get('title', '-')} ({channel.get('id', '-')}) {handle}\n"
        f"Subscribers: {stats.get('subscriberCount', '-')} | "
        f"Videos: {stats.get('videoCount', '-')}"
    )


def _cmd_auth(args: argparse.Namespace) -> int:
    settings = _settings_for(args.scopes, args.account)
    if not 0 <= args.port <= 65535:
        print("error: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    print(f"Account: {settings.account_label}")
    print(f"Using scope profile: {settings.scopes_profile}")
    print(f"Client secrets: {settings.resolved_client_secrets_path}")
    credentials = run_oauth_flow(settings, open_browser=not args.no_browser, port=args.port)
    status = token_status(settings)
    print(f"Token saved: {settings.resolved_token_path}")
    print(f"Granted scopes: {', '.join(status.scope_labels) or '(none reported)'}")
    print(f"Refresh token: {'yes' if credentials.refresh_token else 'no'}")
    _print_channel(settings)
    return 0


def _cmd_mcp(args: argparse.Namespace) -> int:
    settings = _settings_for(None, args.account)
    if args.transport == "stdio":
        from youtube_studio_mcp.mcp_server import run_stdio

        run_stdio(settings)
        return 0

    if not 1 <= args.port <= 65535:
        print("error: --port must be between 1 and 65535", file=sys.stderr)
        return 2
    if not args.path.startswith("/"):
        print("error: --path must start with '/'", file=sys.stderr)
        return 2
    from youtube_studio_mcp.mcp_server import run_streamable_http

    print(
        f"Serving MCP over streamable HTTP at http://{args.host}:{args.port}{args.path} "
        f"(account: {settings.account_label}, scope: {settings.scopes_profile})",
        file=sys.stderr,
    )
    run_streamable_http(args.host, args.port, args.path, settings=settings)
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    settings = _settings_for(None, args.account)
    print(describe_auth(settings))
    status = token_status(settings)
    if not status.exists:
        return 1
    print()
    _print_channel(settings)
    return 0


def _cmd_doctor(args: argparse.Namespace) -> int:
    settings = _settings_for(None, args.account)
    ok = True
    print(f"youtube-studio-mcp {__version__}")
    print(f"account: {settings.account_label}")
    print(f"config dir: {settings.config_dir}")
    print(f"state dir: {settings.state_dir}")
    print(f"token path: {settings.resolved_token_path}")
    print(f"scope profile: {settings.scopes_profile}")
    print(f"read-only: {settings.read_only}")

    try:
        client_type = inspect_client_secrets(settings.resolved_client_secrets_path)
        print(f"[ok] OAuth client secrets: {settings.resolved_client_secrets_path} ({client_type})")
    except ConfigurationError as exc:
        print(f"[warn] {exc}")
        if not settings.resolved_token_path.exists():
            ok = False

    status = token_status(settings)
    if status.exists:
        print(f"[ok] token: {status.path}")
        print(
            f"     valid={status.valid} expired={status.expired} refresh={status.has_refresh_token}"
        )
        print(f"     scopes: {', '.join(status.scope_labels) or 'unknown'}")
    else:
        print(f"[fail] no token at {settings.resolved_token_path}; run `{_auth_command(settings)}`")
        ok = False

    print(
        f"[{'ok' if shutil.which('ffprobe') else 'warn'}] ffprobe: "
        f"{shutil.which('ffprobe') or 'not installed (Shorts detection disabled)'}"
    )

    if status.exists:
        try:
            credentials = load_credentials(settings)
            print(f"[ok] token refresh/load works ({'valid' if credentials.valid else 'usable'})")
            from youtube_studio_mcp.api.client import ApiClient

            channel = ApiClient(settings, QuotaLedger(settings.quota_db_path)).my_channel()
            print(
                "[ok] YouTube Data API reachable: "
                f"{channel.get('snippet', {}).get('title', '-')} ({channel.get('id', '-')})"
            )
        except (NotAuthenticatedError, YouTubeStudioError) as exc:
            print(f"[fail] {exc}")
            ok = False
        except Exception as exc:  # doctor must report, not crash
            print(f"[fail] unexpected error: {exc}")
            ok = False

    print("Doctor:", "OK" if ok else "problems found")
    return 0 if ok else 1


def _cmd_quota(args: argparse.Namespace) -> int:
    settings = _settings_for(None, args.account)
    ledger = QuotaLedger(settings.quota_db_path)
    print(
        format_usage_report(
            ledger.usage_today(),
            db_path=settings.quota_db_path,
            available=ledger.available,
        )
    )
    return 0


def _account_aliases(settings: Settings) -> list[str | None]:
    aliases: list[str | None] = []
    if (settings.state_dir / "token.json").exists():
        aliases.append(None)
    accounts_dir = settings.accounts_dir
    if accounts_dir.is_dir():
        aliases.extend(
            child.name
            for child in sorted(accounts_dir.iterdir())
            if child.is_dir() and (child / "token.json").exists()
        )
    return aliases


def _cmd_accounts(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.adopt:
        return _adopt_legacy_token(settings, args.adopt)

    aliases = _account_aliases(settings)
    if not aliases:
        print(
            "No accounts found. Authorize one with:\n"
            "  ytstudio auth --account teefan\n"
            "  ytstudio auth --account nhudidau"
        )
        return 1

    rows = []
    for alias in aliases:
        account_settings = replace(settings, account=alias)
        status = token_status(account_settings)
        channel = ""
        if args.check and status.exists:
            from youtube_studio_mcp.api.client import ApiClient

            try:
                item = ApiClient(
                    account_settings, QuotaLedger(account_settings.quota_db_path)
                ).my_channel(part="snippet,statistics")
                channel = f"{item.get('snippet', {}).get('title', '-')} ({item.get('id', '-')})"
            except (NotAuthenticatedError, YouTubeStudioError) as exc:
                channel = f"ERROR: {exc}"
        row = [
            account_settings.account_label,
            "yes" if status.exists else "no",
            "yes" if status.valid else ("expired" if status.expired else "no"),
            status.expiry.strftime("%Y-%m-%d %H:%M") if status.expiry else "-",
            truncate(", ".join(status.scope_labels) or "-", 55),
        ]
        if args.check:
            row.append(truncate(channel, 60))
        rows.append(row)

    headers = ["Account", "Token", "Valid", "Expires", "Scopes"]
    if args.check:
        headers.append("Channel")
    print("Accounts in", settings.state_dir)
    print(table(headers, rows))
    if None in aliases:
        print(
            "\nA legacy default token is present. To move it into a named account:\n"
            "  ytstudio accounts --adopt <alias>"
        )
    print(
        "\nAuthorize another account: ytstudio auth --account <alias>\n"
        "Run one MCP server per account with YTSTUDIO_ACCOUNT=<alias>."
    )
    return 0


def _adopt_legacy_token(settings: Settings, alias_raw: str) -> int:
    alias = normalize_account(alias_raw)
    if alias is None:
        print("error: --adopt requires an account alias", file=sys.stderr)
        return 2
    source = settings.state_dir / "token.json"
    destination = settings.accounts_dir / alias / "token.json"
    if destination.exists():
        print(f"error: account {alias!r} already has a token at {destination}", file=sys.stderr)
        return 1
    if not source.exists():
        print(
            f"error: no legacy token at {source}; authorize with "
            f"`ytstudio auth --account {alias}` instead",
            file=sys.stderr,
        )
        return 1
    destination.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(destination.parent, 0o700)
    os.replace(source, destination)
    with contextlib.suppress(OSError):
        os.chmod(destination, 0o600)
    print(f"Adopted legacy token as account {alias!r}.")
    print(f"Token: {destination}")
    print(
        "Next: create another account with `ytstudio auth --account <alias>`, "
        "then run one MCP server per account."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ytstudio",
        description="MCP server for YouTube Studio tasks through official YouTube APIs",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_auth = sub.add_parser("auth", help="authorize a channel with OAuth (opens a browser)")
    _add_account_argument(p_auth)
    p_auth.add_argument(
        "--scopes",
        choices=sorted(SCOPE_PROFILES),
        default=None,
        help="scope profile (default: manage; read is analytics-only, upload is upload-only)",
    )
    p_auth.add_argument(
        "--no-browser", action="store_true", help="print the URL instead of opening one"
    )
    p_auth.add_argument(
        "--port",
        type=int,
        default=0,
        help=(
            "fixed loopback port for the OAuth callback (default: random; useful with SSH tunnels)"
        ),
    )

    p_mcp = sub.add_parser("mcp", help="run the MCP server for one account")
    _add_account_argument(p_mcp)
    p_mcp.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default="stdio",
        help="MCP transport (default: stdio)",
    )
    p_mcp.add_argument("--host", default="127.0.0.1", help="bind address for streamable HTTP")
    p_mcp.add_argument(
        "--port", type=int, default=8820, help="port for streamable HTTP (default: 8820)"
    )
    p_mcp.add_argument("--path", default="/mcp", help="streamable HTTP path (default: /mcp)")

    p_status = sub.add_parser("status", help="show auth state and the authenticated channel")
    _add_account_argument(p_status)
    p_doctor = sub.add_parser("doctor", help="check token, ffprobe, and API reachability")
    _add_account_argument(p_doctor)
    p_quota = sub.add_parser("quota", help="show locally recorded API quota usage")
    _add_account_argument(p_quota)
    p_accounts = sub.add_parser("accounts", help="list local accounts or adopt the legacy token")
    p_accounts.add_argument(
        "--check", action="store_true", help="call the API to show each channel"
    )
    p_accounts.add_argument(
        "--adopt",
        metavar="ALIAS",
        default=None,
        help="move the legacy default token into accounts/<alias>/token.json",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1
    try:
        if args.command == "auth":
            return _cmd_auth(args)
        if args.command == "mcp":
            return _cmd_mcp(args)
        if args.command == "status":
            return _cmd_status(args)
        if args.command == "doctor":
            return _cmd_doctor(args)
        if args.command == "quota":
            return _cmd_quota(args)
        if args.command == "accounts":
            return _cmd_accounts(args)
        parser.error(f"unknown command {args.command!r}")
        return 2
    except (ConfigurationError, NotAuthenticatedError, YouTubeStudioError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
