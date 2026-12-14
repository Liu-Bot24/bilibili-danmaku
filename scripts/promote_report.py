"""Promote a shared report to a permanent, indexable showcase page.

Usage (from the project root, with the site's virtualenv):
    python scripts/promote_report.py <report_id>

Only promoted reports are marked index,follow and listed in sitemap.xml.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from danmaku_backend.services.reports import default_report_store  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip())
        return 2
    target = default_report_store.promote(sys.argv[1].strip())
    print(f"promoted: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
