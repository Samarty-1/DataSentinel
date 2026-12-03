"""Delete table files no snapshot uses from finished local campaigns.

Usage: python scripts/remove_orphan_files.py [--delete] <campaign dir> [<campaign dir> ...]

Campaigns written before snapshot expiry deleted its files keep every overwritten file: about 2.7
of 3.1 GB of table data in a 90-day campaign. Without ``--delete`` this only reports what it would
remove. Run it only on campaigns nothing is writing to.
"""

from __future__ import annotations

import sys
from pathlib import Path

from datasentinel.lakehouse.catalog import NAMESPACES, Lakehouse


def clean(campaign: Path, delete: bool) -> int:
    lake = Lakehouse(
        f"sqlite:///{(campaign / 'catalog' / 'catalog.db').as_posix()}",
        campaign / "warehouse",
        delete_expired_files=False,
    )
    total = 0
    try:
        for namespace in NAMESPACES:
            for ident in lake.catalog.list_tables(namespace):
                count, size = lake.remove_orphan_files(".".join(ident), dry_run=not delete)
                total += size
                if count:
                    print(f"  {'.'.join(ident):30s} {count:6d} files {size / 1e6:8.0f} MB")
    finally:
        lake.close()
    return total


def main(argv: list[str]) -> None:
    delete = "--delete" in argv
    dirs = [Path(a) for a in argv if a != "--delete"]
    if not dirs:
        raise SystemExit(__doc__)
    grand = 0
    for campaign in dirs:
        if not (campaign / "catalog" / "catalog.db").is_file():
            raise SystemExit(f"{campaign}: no catalog/catalog.db")
        print(campaign.name)
        size = clean(campaign, delete)
        grand += size
        print(f"  {'deleted' if delete else 'would delete'} {size / 1e6:.0f} MB")
    print(f"total {'deleted' if delete else 'would delete'}: {grand / 1e9:.1f} GB")


if __name__ == "__main__":
    main(sys.argv[1:])
