"""Release notes for the dashboard's "What's new" dialog.

The release workflow bundles changelog.json (scripts/build_changelog.py, from the
Conventional Commits between tags) into the image. GET /changelog.json serves it to
static/whats-new.js (the same dialog as password-lab): clicking the version badge opens
it, and after an upgrade it opens once by itself (the browser remembers the version it
last saw in localStorage)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CHANGELOG_PATH = Path(__file__).with_name("changelog.json")


def load(path: Path | None = None) -> dict[str, Any]:
    """The bundled notes, or an empty set when missing/unreadable (dev builds)."""
    try:
        data = json.loads((path or CHANGELOG_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"releases": []}
    return data if isinstance(data, dict) else {"releases": []}
