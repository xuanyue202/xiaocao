#!/usr/bin/env python3
"""Record one bounded post-protection model observation from JSON stdin."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from xiaocao.kol.intraday_morning_observation import (
    load_private_input,
    validate_observation,
    write_observation,
)
from xiaocao.kol.morning_snapshot import DEFAULT_ROOT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--print-template", action="store_true")
    args = parser.parse_args(argv)
    try:
        input_value = load_private_input(args.input, root=DEFAULT_ROOT)
        if args.print_template:
            runtime = {"status": "not_evaluable", "holding_effects": [],
                       "risk_effects": [], "unexecuted_plan_effects": [], "reasons": []}
            template = {
                "schema_version": "xiaocao-intraday-morning-observation.v1",
                "authority": 0, "input_sha256": input_value.get("input_sha256"),
                "assessed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
                "model_id": "REPLACE_WITH_ACTUAL_MODEL", "scope": "research_observer",
                "model_thread_id": "REPLACE_WITH_ACTUAL_THREAD",
                "paper": runtime, "app": dict(runtime), "formal_policy_effect": "none",
                "execution_effect": "none", "gaps": [],
            }
            print(json.dumps({
                "bound_input": input_value,
                "assessment_template": template,
            }, ensure_ascii=False, sort_keys=True))
            return 0
        assessment = json.load(sys.stdin)
        value = validate_observation(input_value, assessment)
        path = write_observation(DEFAULT_ROOT, input_value, value)
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "deferred", "authority": 0,
                          "reason": str(exc) or type(exc).__name__}, ensure_ascii=False))
        return 2
    print(json.dumps({"status": "recorded", "authority": 0,
                      "observation_path": str(path),
                      "observation_sha256": value["observation_sha256"],
                      "formal_policy_effect": "none", "execution_effect": "none"},
                     ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
