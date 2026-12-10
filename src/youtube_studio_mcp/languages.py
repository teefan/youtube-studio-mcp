"""Language-code validation and caption filename inference.

YouTube caption tracks and video localizations use BCP-47 codes. The vlog
pipeline names subtitle files with Facebook-style locale suffixes such as
``.vi_VN.srt``, ``.en_US.srt``, and ``.zh_TW.srt``; this module maps those to
the codes YouTube expects (``vi``, ``en``, and ``zh-Hant``).
"""

from __future__ import annotations

import re
from pathlib import Path

from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.limits import CAPTION_NAME_MAX_BYTES

_LANGUAGE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")

# YouTube uses script subtags for Chinese; map the common region-style codes.
_LANGUAGE_ALIASES = {
    "zh-tw": "zh-Hant",
    "zh-hk": "zh-Hant",
    "zh-hant": "zh-Hant",
    "zh-cn": "zh-Hans",
    "zh-hans": "zh-Hans",
}

# Filename suffixes produced by the vlog pipeline and common FB/TikTok tools.
_CAPTION_LOCALE_ALIASES = {
    "vi_vn": "vi",
    "en_us": "en",
    "zh_tw": "zh-Hant",
    "zh_hk": "zh-Hant",
    "zh_hant": "zh-Hant",
    "zh_cn": "zh-Hans",
    "zh_hans": "zh-Hans",
}


def normalize_language_code(value: str) -> str:
    """Validate and normalize a BCP-47 language code."""
    value = (value or "").strip()
    if not value:
        raise ToolInputError("language code is required")
    normalized = value.replace("_", "-")
    alias = _LANGUAGE_ALIASES.get(normalized.lower())
    if alias:
        return alias
    if not _LANGUAGE_RE.fullmatch(normalized):
        raise ToolInputError(
            f"invalid language code {value!r}; use BCP-47 codes such as vi, en, en-US, or zh-Hant"
        )
    return normalized


def infer_caption_language(filename: str) -> str:
    """Infer a YouTube language code from ``<name>.<locale>.srt`` filenames.

    The locale is the final dot-separated suffix before the caption extension.
    ``.vi_VN`` maps to ``vi``, ``.en_US`` to ``en``, and ``.zh_TW`` to
    ``zh-Hant``. Unknown locale suffixes are normalized as BCP-47.
    """
    name = Path(filename).name
    stem = Path(name).stem
    if "." not in stem:
        raise ToolInputError(
            f"cannot infer a language from {name!r}; name the file "
            "<name>.vi_VN.srt, <name>.en_US.srt, or <name>.zh_TW.srt, or use "
            "language_overrides"
        )
    suffix = stem.rsplit(".", 1)[1]
    alias = _CAPTION_LOCALE_ALIASES.get(suffix.lower().replace("-", "_"))
    if alias:
        return alias
    return normalize_language_code(suffix)


def validate_caption_name(name: str, language: str) -> str:
    """Return a caption track name within YouTube's 150 UTF-8 byte limit."""
    name = (name or "").strip() or language
    byte_length = len(name.encode("utf-8"))
    if byte_length > CAPTION_NAME_MAX_BYTES:
        raise ToolInputError(
            f"caption track name is {byte_length} UTF-8 bytes; YouTube allows at most "
            f"{CAPTION_NAME_MAX_BYTES}"
        )
    return name
