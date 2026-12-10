from __future__ import annotations

from youtube_studio_mcp.cli import main


def test_accounts_adopt_moves_legacy_token(monkeypatch, tmp_path, capsys) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("YTSTUDIO_STATE_DIR", str(state))
    monkeypatch.setenv("YTSTUDIO_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("YTSTUDIO_ACCOUNT", raising=False)

    legacy = state / "token.json"
    legacy.write_text('{"token": "legacy"}', encoding="utf-8")

    assert main(["accounts", "--adopt", "teefan"]) == 0
    destination = state / "accounts" / "teefan" / "token.json"
    assert destination.exists()
    assert not legacy.exists()
    assert '"legacy"' in destination.read_text(encoding="utf-8")
    assert "Adopted legacy token" in capsys.readouterr().out


def test_accounts_adopt_refuses_existing_alias(monkeypatch, tmp_path, capsys) -> None:
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("YTSTUDIO_STATE_DIR", str(state))
    monkeypatch.setenv("YTSTUDIO_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.delenv("YTSTUDIO_ACCOUNT", raising=False)

    (state / "token.json").write_text('{"token": "legacy"}', encoding="utf-8")
    existing = state / "accounts" / "teefan" / "token.json"
    existing.parent.mkdir(parents=True)
    existing.write_text('{"token": "existing"}', encoding="utf-8")

    assert main(["accounts", "--adopt", "teefan"]) == 1
    assert "already has a token" in capsys.readouterr().err
    assert existing.read_text(encoding="utf-8") == '{"token": "existing"}'
