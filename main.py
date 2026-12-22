#!/usr/bin/env python3
"""Sandbox entrypoint for make.fun harness program/v1.

Copies PREDICTED.json from MAKEFUN_BOT_DIR (default /bot) to
MAKEFUN_OUTPUT_DIR (default /output). Stdlib only, no network.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        if not src.is_file():
            raise FileNotFoundError(f"missing source file {src}")
        try:
            text = src.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"source is not valid UTF-8: {exc}") from exc
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"source is not valid JSON: {exc}") from exc
        output_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    except Exception as exc:
        print(f"error: failed to copy {src} -> {dst}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
