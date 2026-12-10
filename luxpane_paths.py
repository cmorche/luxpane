"""Cross-platform configuration directory helper for LuxPane (Linux & Windows)."""

from __future__ import annotations

import os
from pathlib import Path


def get_config_dir() -> Path:
    """Return %APPDATA%\\LuxPane on Windows, or ~/.config/luxpane on Linux/macOS."""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "LuxPane"
    return Path.home() / ".config" / "luxpane"
