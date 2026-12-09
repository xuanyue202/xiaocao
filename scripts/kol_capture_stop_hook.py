#!/usr/bin/env python3
"""Read-only business completion gate for this project's local capture turns."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from xiaocao.kol.completion_gate import hook_result


if __name__ == "__main__":
    try:
        payload = json.load(sys.stdin)
        result = hook_result(payload, ROOT)
    except (ValueError, TypeError):
        result = {}  # Malformed input proves no session scope.
    print(json.dumps(result, ensure_ascii=False))
