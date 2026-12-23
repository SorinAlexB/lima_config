#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml


def load_yaml(path: Path) -> object:
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    paths = [Path(item) for item in argv[1:]] or [
        root / "opencrs.yaml",
        root / ".github" / "workflows" / "ci.yml",
    ]
    for path in paths:
        data = load_yaml(path)
        if data is None:
            raise SystemExit(f"{path} is empty")
        print(f"yaml-ok {path}")
    manifest = json.loads((root / "modules.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or "modules" not in manifest:
        raise SystemExit("modules.json is missing modules")
    print("json-ok modules.json")
    lima = load_yaml(root / "opencrs.yaml")
    if not isinstance(lima, dict):
        raise SystemExit("lima config must be a mapping")
    required = {
        "minimumLimaVersion": "2.0.0",
        "arch": "x86_64",
        "memory": "4GiB",
        "disk": "60GiB",
    }
    for key, expected in required.items():
        if lima.get(key) != expected:
            raise SystemExit(f"lima {key} must be {expected}")
    probes = lima.get("probes")
    if not isinstance(probes, list) or not probes:
        raise SystemExit("lima probes must verify provisioning")
    probe_text = json.dumps(probes)
    for needle in ("docker", "buildx", "uv"):
        if needle not in probe_text:
            raise SystemExit(f"lima probes must check {needle}")
    if "poetry" in probe_text:
        raise SystemExit("lima probes must not require poetry")
    print("lima-keys-ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
