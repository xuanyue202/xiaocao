# Protective monitor owner

Select the exact scheduler role; first action is already prescribed in its prompt.

| Role | Original process / order | Authority |
|---|---|---|
| xiaocao-intraday-monitor | live_monitor.py --execute-sells --post-protection-phase opening once; after terminal book_b_live_intraday.py --date today --phase opening --execute-sells once | Opening protection; paper then APP |
| xiaocao-intraday-risk-precheck-1425 | book_b_live_precheck_startup.sh once at14:18 prewake | Launcher gates14:25, paper then APP even on failure |
| xiaocao-intraday-monitor-1455 | book_b_live_closing_startup.sh once at14:38 prewake | Launcher gates14:45, APP then paper even on failure |

Retain exact identity/Thread and launcher until all branches terminate. No model
sleep, second launcher or manual duplicate child. On holidays the APP calendar
gate skips before credentials/history; do not query APP or recover notices there.
Closing's first shell call is its startup launcher, which loads its own required
references; don't put planning/source scans before it.

## Observe, protect, recover

Read [shared contract](../automation-context.md), Contract §4/§6 and matching
[automation-intraday.md](../automation-intraday.md) branch. Use only already-valid
KOL policy through normal consumers. Before both business branches terminate,
no KOL context/report/preparation status, source refresh, semantic dispatch/
publication or analysis write is allowed. Precheck and closing never add such
work. Opening may run only the private authority-zero post-protection observer
defined below, with no policy or execution effect. Why: support work cannot
consume protective exit time.

Current account-bound owned lots/sellable, T+1, market/liquidity, capital keys,
plan identity/claim and exact native readback govern SELL. Ordinary soft exits
wait for closing; hard/protective exits retain their actual scope. Closing uses
best-bid-aware limit and14:57 cap; record late starts honestly. Preserve original
phase when late. Existing/deferred BUY remains with its owner; never resize it.

Classified full-account read failures may use the implemented sellable_only port
with same account/date/owned-lot/current-sellable proofs. It has no cash/NAV/BUY/
EOD authority. Independent lots/new dated legal SELL are not automatically stopped
by a historical order; old UNKNOWN remains original claim/no replay. Inspect real
failure and diagnostic evidence, not an assumed missing port. Use owned repair
and exact original-plan continuation; no cancel/replacement/submit replay.
The original non-EOD runner classifies canonical prior-day BUYs for deferred
readback before APP reads, then checks current owned/sellable proof. This grants
only the owned-SELL checkpoint; same-day BUY uncertainty and missing/tampered
sources remain explicit gates. EOD and new-BUY capital admission stay separate.

Original APP keeps claimed SELL progress/terminal observation within original
120s budget capped14:57; ACK/PARTIAL/UNKNOWN are pending. Keep raw evidence and
unsold amount; no age-based terminal or assumed fill. Source/repair/soft timing
WHY is in Contract and BOOK_B_WORKFLOW, not a second strategy rule here.

## After both business branches

After the opening Paper and APP business branches have both reached their actual
terminal or exact unresolved readback, the opening owner materializes one
private authority-zero Xiaocao morning input with
`kol_intraday_morning_input.py --date today --phase opening`, appending the exact
current Paper output's `--paper-receipt` and `--paper-receipt-sha256` plus the
exact current APP archive output's `--app-checkpoint`, `--app-run-id`, and
computed `--app-checkpoint-sha256`. Never discover or substitute a latest file.
This side observer
is non-blocking: it reads only a current verified live snapshot plus the
producer-bound Paper terminal/risk receipt and APP phase receipt from the same
verified Automation/Thread. If the input
is still fresh, the task model may assess holdings, risk and unexecuted plans and
first reads the exact schema with
`kol_intraday_morning_observation.py --input <path> --print-template`, then records
the completed `assessment_template` JSON through the same command without
`--print-template`; the printed envelope includes the full bound input so the model
must actually evaluate its views and separate APP/Paper checkpoints. Replace both
the actual model and current Thread placeholders; the record must
state `formal_policy_effect=none` and `execution_effect=none`.  It never delays or
replays protection, publishes a policy, changes a plan, extends snapshot validity,
or writes a trading ledger.  Missing, expired, replay, conflicted or stale inputs
remain an explicit no-effect gap.  Sparse formal semantic work and independent
review retain their separate existing claim/publication boundary.

After that bounded fresh-input attempt, opening owner runs
research_book_b_forward.py --phase monitor --checkpoint-phase opening once.
Precheck/closing launchers already run their research branch: do not add another
call. A control no-op/duplicate/non-trading/rejected checkpoint has no acquisition;
an authorized business no_action/NO_OWNED_LOTS still may advance the original
research. Keep original phase; only closing models soft exits.

Check original branch receipts, lots/orders/fills and native_readback_evidence.
Retry proved pre-send pending WeCom notices through existing outboxes; retain
uncertain claims. Separate APP/Paper/research status and actual cash/NAV freshness.
A gate stop is not a completed full monitor. Finish after owned recovery or exact
unresolved readback/budget limit; no expired-window replay or extra KOL work.

Explicitly user-authorized one-off exploratory BUYs may have a separately registered
experimental_monitor_contexts receipt. The production loader validates the unchanged
canonical intent, original decision hash, exact proved full fill and current owned
quantity before using the existing v5 exit profile. This context grants no entry,
KOL-policy or parameter authority and never rewrites the morning bundle. Missing or
mismatched context remains strategy_source_unproven; T+1 and current exit guards apply.
