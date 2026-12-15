#!/usr/bin/env python3
"""Run one sealed, post-business Xiaocao A/B/C shadow manifest."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from xiaocao.research.kol_risk_shadow import evaluate, write_once


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        report = evaluate(manifest)
        path = write_once(args.output, report)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "deferred", "authority": 0,
                          "reason": str(exc) or type(exc).__name__}, ensure_ascii=False))
        return 2
    print(json.dumps({"status": "recorded", "authority": 0,
                      "report_path": str(path.resolve()),
                      "report_sha256": report["report_sha256"],
                      "scope": report["scope"],
                      "production_mutations": 0}, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
