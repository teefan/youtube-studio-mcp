from __future__ import annotations

import pytest

from youtube_studio_mcp.config import Settings


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(config_dir=tmp_path / "config", state_dir=tmp_path / "state")
