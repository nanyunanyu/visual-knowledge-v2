"""Unified management CLI for Visual Knowledge V2."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import migrate_v1, rebatch_images, sync_collectors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vk-v2")
    sub = parser.add_subparsers(dest="command", required=True)

    m = sub.add_parser("migrate-v1", help="Migrate full V1 database and images into V2")
    m.add_argument("--from-pg", default=None)
    m.add_argument("--from-sqlite", type=Path, default=None)
    m.add_argument("--v1-images-dir", type=Path, default=None)
    m.add_argument("--v1-secrets-dir", type=Path, default=None)
    m.add_argument("--image-mode", choices=("in-place", "copy", "hardlink"), default="in-place")
    m.add_argument("--verify-images", action="store_true")
    m.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("sync-collectors", help="Sync collectors/ directory scripts into PostgreSQL")
    s.add_argument("--dir", type=Path, default=None)

    sub.add_parser("rebatch-images", help="Store existing asset images in numbered 3,000-image batches")

    args = parser.parse_args(argv)
    if args.command == "migrate-v1":
        res = migrate_v1.migrate_v1(
            from_pg=args.from_pg,
            from_sqlite=args.from_sqlite,
            v1_images_dir=args.v1_images_dir,
            v1_secrets_dir=args.v1_secrets_dir,
            image_mode=args.image_mode,
            verify_images=args.verify_images,
            dry_run=args.dry_run,
        )
    elif args.command == "sync-collectors":
        res = sync_collectors.sync_collectors(args.dir)
    else:
        res = rebatch_images.rebatch_images()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
