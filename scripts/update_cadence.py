#!/usr/bin/env python3
"""Refresh the contribution cadence bars without profile-only secrets."""

from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

if __package__:
    from .update_profile import (
        CADENCE_WEEKS,
        GitHub,
        ROOT,
        get_code_stats,
        get_contribution_data,
        get_repositories,
        parse_cadence_data,
        set_cadence_bars,
    )
else:
    from update_profile import (
        CADENCE_WEEKS,
        GitHub,
        ROOT,
        get_code_stats,
        get_contribution_data,
        get_repositories,
        parse_cadence_data,
        set_cadence_bars,
    )


def refresh_cadence_svgs(api: GitHub) -> None:
    today = datetime.now(timezone.utc).date()
    repos = get_repositories(api)
    if not repos:
        raise RuntimeError("No public repositories found for cadence refresh.")
    author_id, _, _ = get_contribution_data(api, today - timedelta(days=365), today)
    *_, cadence = get_code_stats(api, repos, author_id)
    values = parse_cadence_data(cadence)
    if len(values) != CADENCE_WEEKS:
        raise RuntimeError("GitHub returned an incomplete weekly cadence.")

    for mode in ("dark", "light"):
        path = ROOT / f"{mode}_mode.svg"
        root = ET.parse(path).getroot()
        set_cadence_bars(root, values, 470, light=mode == "light")
        path.write_bytes(ET.tostring(root, encoding="utf-8", xml_declaration=True))


def main() -> int:
    try:
        refresh_cadence_svgs(GitHub())
        print(f"Updated the {CADENCE_WEEKS}-week commit cadence bars.")
        return 0
    except (RuntimeError, ValueError, StopIteration, KeyError) as error:
        print(f"Cadence refresh failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
