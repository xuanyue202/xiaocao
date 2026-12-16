# Scheduler record compatibility review

Baseline: 015b0ec4c9b26b83415ea020ab84413aecd65e60
Scoped diff: src/xiaocao/automation_run.py; tests/test_automation_run.py.
Specification: PRD.md in this directory.

Independent Standards review: no findings. AGENTS.md and docs/TESTING.md
checked; no actionable code smells.
Independent Spec review: no findings. Initial tool record accepted, legacy
headers/prelude and exact Automation/Thread/day/hash preserved. Earlier human,
agent and unrelated tool records remain terminal identity failures.
Implementer assessment: no actionable findings to fix or re-review.

Validation: failure reproduced with new focused test before patch (1 failed,
17 passed); after patch all 18 focused offline tests passed. git diff --check
passed. Exact original current-session parser readback succeeded with header
SHA-256 2a9a62368fe7ff7f997b6f2b1f28b8dfdcbd82ccc63992e9950137e8372a4573.
No APP engineering test, broker read or business replay was run. This is parser
verification only; natural business adoption remains unproved. The two original
commands each exited 2 INITIAL_SCHEDULER_ID_MISMATCH, before business receipts.
Private observer and funded research had no acquisition under rejected-checkpoint
gates. This missed protection checkpoint is not retroactively completed.

Cause: scheduler serialization now provides model-authored instructions as an
initial codex_app automation_update function_call_output, while parser inspected
only user messages. Prevention: decode both structural forms, stop scanning at
the first owner/agent action and cover foreign/malformed/later tool records.

No schedule, capital, account, claim, strategy or order changes; no notifications.
Reviewed at: 2026-12-16T09:39:57.722755+08:00
