from __future__ import annotations

import json
from pathlib import Path


def test_replay_module_has_no_live_output_default():
    from scripts.research_morning_snapshot_replay import DEFAULT_INBOX

    assert DEFAULT_INBOX == Path.home() / ".local/share/xiaocao-morning-inbox"
    assert "output/live" not in str(DEFAULT_INBOX)


def test_model_output_must_bind_both_real_inputs(tmp_path):
    from scripts.research_morning_snapshot_replay import _model_cases

    cases = []
    for name, snapshot in (("A", None), ("B", "c" * 64)):
        cases.append({"case": name, "authority": 0,
            "input_bindings": {"freeze_sha": "a" * 64, "request_sha": "b" * 64,
                               "snapshot_sha": snapshot},
            "candidate_order": ["1", "2"], "action": "keep_baseline",
            "formal_effect_proposal": {"eligible_codes": [], "wait": False,
                                       "skip_codes": [], "mode_overrides": []}})
    path = tmp_path / "model.json"
    path.write_text(json.dumps({"cases": cases, "delta": {"authority": 0}}))
    a, b, _ = _model_cases(path, freeze_sha="a" * 64, request_sha="b" * 64,
                           snapshot_sha="c" * 64, frozen_codes=["1", "2"])
    assert a["input_bindings"]["snapshot_sha"] is None
    assert b["input_bindings"]["snapshot_sha"] == "c" * 64
