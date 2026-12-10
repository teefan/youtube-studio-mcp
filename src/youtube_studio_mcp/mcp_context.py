"""Shared runtime objects for MCP tools."""

from __future__ import annotations

from dataclasses import dataclass, field

from youtube_studio_mcp.api.client import ApiClient
from youtube_studio_mcp.config import Settings, get_settings
from youtube_studio_mcp.quota import QuotaLedger
from youtube_studio_mcp.uploads import UploadJobManager


@dataclass
class AppContext:
    """Shared runtime objects for MCP tools."""

    settings: Settings
    ledger: QuotaLedger
    api: ApiClient = field(init=False)
    uploads: UploadJobManager = field(default_factory=UploadJobManager)

    def __post_init__(self) -> None:
        self.api = ApiClient(self.settings, self.ledger)

    @classmethod
    def create(cls, settings: Settings | None = None) -> AppContext:
        settings = settings or get_settings()
        return cls(settings=settings, ledger=QuotaLedger(settings.quota_db_path))
