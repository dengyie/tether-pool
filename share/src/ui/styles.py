"""Compiled Tailwind CSS loader with safe fallback for pre-build tests."""

from __future__ import annotations

from pathlib import Path

_STATIC_CSS = Path(__file__).resolve().parent / 'static' / 'app.css'
_FALLBACK_CSS = (
    '.table-wrap{overflow-x:auto;position:relative}'
    '.endpoint p{overflow-wrap:anywhere}'
    '.chip.usage-chip-active{border-color:currentColor}'
    '.usage-bar-track{display:flex}'
)


def load_css() -> str:
    """Return compiled frontend CSS when present, else minimal structural fallback."""
    try:
        css = _STATIC_CSS.read_text(encoding='utf-8')
        if css.strip():
            return css
    except OSError:
        pass
    return _FALLBACK_CSS


_CSS = load_css()
