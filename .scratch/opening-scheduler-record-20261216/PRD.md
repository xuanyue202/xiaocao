# Initial scheduler tool-record compatibility

Status: validated; current business checkpoint remains rejected

Baseline: 015b0ec4c9b26b83415ea020ab84413aecd65e60
Scope: src/xiaocao/automation_run.py and tests/test_automation_run.py.

The 2026-12-16 opening task has a structurally injected AGENTS/environment user
prelude followed by an initial codex_app automation_update function_call_output.
Its output carries Automation ID xiaocao-intraday-monitor; the actual session ID
is 01a27c7e-de42-7543-bfbe-a2b912e97464. Existing validation only reads user headers,
so both prescribed business invocations exited 2 before clients or run receipts.

Accept this initial scheduler tool result as the header, retaining legacy user
headers, exact Automation/Thread, same-day and header hash validation. Reject
foreign/malformed tools, foreign IDs and later records after human or agent work.
Do not scan past an earlier owner/header. This changes record decoding only;
order, account, capital, strategy, claims and execution authority remain intact.

Both business commands already ran ONCE. Preserve their failure results; do not
rerun either, substitute prior/latest receipts, acquire observer input or run
funded research after this rejected checkpoint. Validate the repaired parser
read-only against the exact current session and use offline identity tests only.
