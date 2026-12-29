from __future__ import annotations

import argparse
import sys
from pathlib import Path

from opencrs_lima.manifest import ManifestError, load_manifest, select_modules, topological_order
from opencrs_lima.runner import expand_clone_root, run_modules


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opencrs-modules")
    parser.add_argument("--manifest", default=str(Path(__file__).resolve().parents[1] / "modules.json"))
    parser.add_argument("--root")
    parser.add_argument("--modules")
    parser.add_argument("--skip")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--report-dir")
    parser.add_argument("--list", action="store_true")
    return parser


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        manifest = load_manifest(args.manifest)
        only = _csv(args.modules)
        skip = _csv(args.skip)
        if args.list:
            enabled, skipped = select_modules(manifest, only=only or None, skip=skip or None)
            for module in topological_order(manifest["modules"]):
                print(module["id"])
            print("enabled " + ",".join(module["id"] for module in enabled))
            print("skipped " + ",".join(item["id"] for item in skipped))
            return 0
        report = run_modules(
            manifest,
            root=expand_clone_root(manifest, args.root),
            only=only or None,
            skip=skip or None,
            dry_run=args.dry_run,
            report_dir=Path(args.report_dir).expanduser() if args.report_dir else None,
        )
    except ManifestError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 1 if report["failed"] else 0
