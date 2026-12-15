#!/usr/bin/env python3
"""Materialize a private post-protection Xiaocao intraday model input."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.intraday_morning_input import (
    build_intraday_review_input,
    read_paper_observation,
    write_private_input,
)
from xiaocao.kol.morning_snapshot import DEFAULT_ROOT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--as-of")
    parser.add_argument("--snapshot-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--paper-checkpoint", type=Path)
    parser.add_argument("--paper-receipt", type=Path)
    parser.add_argument("--paper-receipt-sha256")
    parser.add_argument("--app-checkpoint", type=Path)
    parser.add_argument("--app-run-id")
    parser.add_argument("--app-checkpoint-sha256")
    parser.add_argument("--expected-fingerprint")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--phase", choices=("opening", "sparse"))
    args = parser.parse_args(argv)
    current = (
        datetime.fromisoformat(args.as_of.replace("Z", "+00:00"))
        if args.as_of else datetime.now(ZoneInfo("Asia/Shanghai"))
    )
    if args.date == "today":
        args.date = current.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    try:
        paper_observation = None
        app_checkpoint = args.app_checkpoint
        if args.phase is not None:
            expected_automation = (
                "xiaocao-intraday-monitor" if args.phase == "opening"
                else "xiaocao-intraday-monitor-05"
            )
            if os.environ.get("CODEX_AUTOMATION_ID") != expected_automation:
                raise ValueError("INTRADAY_MORNING_AUTOMATION_IDENTITY_REQUIRED")
            if (
                args.paper_receipt is None
                or not args.paper_receipt_sha256
                or args.app_checkpoint is None
                or not args.app_run_id
                or not args.app_checkpoint_sha256
            ):
                raise ValueError("INTRADAY_MORNING_EXACT_RUN_BINDINGS_REQUIRED")
            paper_observation = read_paper_observation(
                args.repo_root, trade_date=args.date, as_of=current,
                phase=args.phase, automation_id=expected_automation,
                receipt_path=args.paper_receipt,
                receipt_sha256=args.paper_receipt_sha256,
            )
        value = build_intraday_review_input(
            trade_date=args.date,
            as_of=current,
            snapshot_root=args.snapshot_root,
            paper_checkpoint=args.paper_checkpoint,
            app_checkpoint=app_checkpoint,
            expected_snapshot_fingerprint=args.expected_fingerprint,
            expected_app_run_id=args.app_run_id,
            expected_app_file_sha256=args.app_checkpoint_sha256,
            paper_observation=paper_observation,
            phase=args.phase or "research",
        )
        path = write_private_input(DEFAULT_ROOT, value)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"status": "deferred", "authority": 0,
                          "reason": str(exc) or type(exc).__name__}, ensure_ascii=False))
        return 2
    snapshot = value["morning_snapshot"]
    print(json.dumps({
        "status": "ready", "authority": 0, "input_path": str(path),
        "input_sha256": value["input_sha256"],
        "snapshot_status": snapshot.get("status"),
        "snapshot_fingerprint": value["morning_snapshot_fingerprint"],
        "snapshot_content_sha256": (snapshot.get("source") or {}).get("content_sha256"),
        "checkpoint_status": {k: v["status"] for k, v in value["checkpoints"].items()},
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
