#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the daily mobile update feed from the freshly generated snapshot.json.

Outputs (in --out):
  snapshot.json.gz  compressed snapshot consumed by the Android updater
  manifest.json     version + SHA-256 + size metadata

The Android app downloads snapshot.json.gz, verifies it, stores the raw JSON
locally and substitutes it for the embedded football-data block at next load.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--snapshot", type=Path, default=Path("data/snapshot.json"))
    parser.add_argument("--out", type=Path, default=Path("feed"))
    args = parser.parse_args()

    data = args.snapshot.read_bytes()
    snapshot = json.loads(data.decode("utf-8"))
    version = str(snapshot.get("generated_at_utc") or snapshot.get("generated_at_cst") or "")
    if not version:
        raise SystemExit("snapshot 缺少 generated_at_utc / generated_at_cst，无法生成版本号")

    gz = gzip.compress(data, compresslevel=9, mtime=0)
    manifest = {
        "schema": 1,
        "version": version,
        "generated_at_utc": snapshot.get("generated_at_utc", ""),
        "generated_at_cst": snapshot.get("generated_at_cst", ""),
        "generated_local": snapshot.get("generated_local", ""),
        "season": snapshot.get("season", ""),
        "counts": snapshot.get("counts", {}),
        "snapshot_file": "snapshot.json.gz",
        "snapshot_size": len(data),
        "snapshot_sha256": hashlib.sha256(data).hexdigest(),
        "snapshot_gz_size": len(gz),
        "snapshot_gz_sha256": hashlib.sha256(gz).hexdigest(),
        "published_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "snapshot.json.gz").write_bytes(gz)
    (args.out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
