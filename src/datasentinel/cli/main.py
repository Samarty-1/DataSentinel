"""``datasentinel`` command-line entry point."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from datasentinel import __version__
from datasentinel.core.config import Settings


def _info(settings: Settings) -> int:
    print(
        json.dumps(
            {
                "version": __version__,
                "profile": settings.profile.value,
                "data_dir": str(settings.data_dir),
                "event_log": str(settings.event_log_path),
                "catalog": settings.catalog_uri,
                "warehouse": str(settings.warehouse_path),
                "operational_db": settings.operational_db_url,
            },
            indent=2,
        )
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="datasentinel", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("info", help="show the active profile and storage locations")
    args = parser.parse_args(argv)

    settings = Settings()
    if args.command == "info":
        return _info(settings)
    parser.error(f"unknown command {args.command}")  # pragma: no cover - argparse exits first
    return 2  # pragma: no cover


if __name__ == "__main__":
    sys.exit(main())
