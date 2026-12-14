# Founder Securities native AX helper

## Independent SELL proof (2026-10-22)

The production SELL adapter has a scoped positions/today-orders preflight. It proves the bound account, complete structural rows, owned-code quantity/sellable and exact order identities without requiring unrelated position prices, funds summary, trades or the cancel surface. Full-account fallback is permitted only for the explicitly classified read failures; identity/date mismatches remain terminal. The separate `book-b-sellable-only.v1` projection has no cash/NAV authority, never writes accounting observations and is forbidden for BUY and EOD. Existing batch/per-order dialog checks, credential fences, T+1, market/quantity guards and exact-once claims remain binding. Offline adapter tests and a real read-only APP capture are separate acceptance evidence; neither proves a future fill.


Use this branch for the macOS Founder Securities 6.12 native helper under
`native/foundersc_ax_executor/`.

Read Operating Contract §1a for this deployment's APP-server simulation and
its separation from local paper fills. For runtime faults, use
`book-b-live-repair.md`: urgent AX/project-code repair, minimum necessary
validation and state-bound continuation first; root-cause work follows the
terminal outcome. UI observation supports diagnosis; project code owns execution.

## Commands

Run from the Xiaocao repository root:

```bash
PYTHONPATH=src python3 scripts/foundersc_native_ax.py remote-bootstrap
PYTHONPATH=src python3 scripts/foundersc_native_ax.py build
PYTHONPATH=src python3 scripts/foundersc_native_ax.py version
PYTHONPATH=src python3 scripts/foundersc_native_ax.py preflight
PYTHONPATH=src python3 scripts/foundersc_native_ax.py probe
```

On a freshly pulled local or remote checkout, always start with
`remote-bootstrap --table-audit`. It is credential-free and UI-read-only: it
builds the source-hash-pinned helper and returns Git/runtime-source cleanliness,
source digest, app/Accessibility/screen/surface state, Keychain metadata, and
one `guidance.next_action`. Exit 0 only means the JSON receipt was produced;
read `guidance.status` and `guidance.next_action` before acting.

## Mandatory Agent state machine

On `dependency_recovery_wait` with `recovery_kind=app_session_reset`, read
[the session recovery branch](morning-session-recovery.md) and complete it in
the original owner. This distinct, claim-bound generation replaces endless
pre-secret polling; ordinary unknown password actions retain their fence.

After every permitted action, rerun `remote-bootstrap`; never chain remembered
steps from an earlier receipt.

| Next action | Agent rule |
|---|---|
| `review_runtime_source_changes` | Stop and report. Preserve all WIP; never reset/clean it or claim SHA provenance. |
| `unlock_macos`, `restore_verifiable_macos_login_state` | Human blocker. Never access Keychain or inject a password. |
| `launch_foundersc` | Run the returned fixed-bundle command once, wait for a stable window, rerun bootstrap. |
| `grant_accessibility_to_codex_or_terminal` | Human blocker; rerun after the permission is granted. |
| `configure_trade_keychain` | Human interactive TTY only; do not run in Automation or transfer the item. |
| `fill_login_password_then_solve_captcha` | The authorized morning recovery includes this step. Run the returned fill once, then fresh screenshot -> exactly four digits -> field readback -> one login press; prove same-account readiness before signalling the original runner. |
| `unlock_trade_once` | Requires current user authorization. Run the returned command once. Unknown, mismatch, or `unlock_unproven` never retries. |
| `open_ordinary_trade_surface_then_reprobe` | Navigate without touching code/price/quantity/submit controls, then rerun. |
| `none` | Helper foundation is ready. The live runner must still prove native positions/orders/trades, the account-bound funds summary embedded in the positions capture, and order-page capabilities before `supports_submit=true`. |
| `inspect_native_receipt` | Stop on unknown/incomplete state; preserve the receipt and do not improvise clicks. |

The in-session empty-confirm validation uses a distinct exact `AXWindow` with `AXDialog` subrole:
`请输入交易密码解锁!`, alert description, and one `确定` button with identifier
`action-button--998`. Only the pre-secret unlock path may close this bound
validation dialog; require disappearance and fresh target binding before the
one permitted unlock attempt. It is not a credential rejection and does not
relax the durable prohibition on repeating an attempted/uncertain password.
First-client-login recovery does not gain this dialog authority.

Manual password assistance is `focus-unlock`. It only raises the app and
focuses the unique secure field; the user types and confirms.

An app restart is a distinct `client_login_required` state. The explicit
`fill-login-keychain --acknowledge-local-password-fill` path may fill only the
Keychain-backed trade password and focus the unique CAPTCHA field. It must
never press `登录`; CAPTCHA stays in the slow recovery plane and unattended
recovery remains unproven.
After activating the client, the helper re-observes and binds the same account,
process, window, password and CAPTCHA controls before receiving the secret.
An empty password field requires a successful string readback; a missing or
non-string AX value never proves clearing.

Before a first-login secret is read, check blocking notices. Only one exact
account/window-bound `请输入交易密码!` validation sheet may be dismissed;
prove disappearance and rebind the same controls before fill. Credential
rejection and unknown/ambiguous dialogs return `client_login_notice_blocked`.
Check the same binding and absence of blocking dialogs again after fill/focus. The secure-field
readback length must also match the supplied secret; a silent AX no-op fails.
`client_login_password_filled` means ready for CAPTCHA, not authenticated;
`client_login_notice_dismissed` records that bounded validation-notice action.

The authorized morning recovery includes Codex visual CAPTCHA recognition.
Before any saved-password fill, require the original runner's account-bound
canonical credential-health readback to permit `app_client_login`. A persisted
`attempt_claimed`/`unproven_no_retry`, damaged record or mismatched account permits
readback only; bootstrap and the raw fill helper do not clear that fence.
Use `remote-bootstrap --table-audit`; if absent, launch the returned fixed
bundle and re-probe. On the bound login page execute the returned
`fill-login-keychain --acknowledge-local-password-fill` once. Require a fresh
screenshot, exactly four recognized digits, field readback, and one login
press. Re-probe after authentication, open ordinary trade through read-only
navigation if needed, and prove the same-account ready surface. Signal the
exact original dependency request once; the runner performs its own readback.
Keep GUI actions under the existing APP session guard. Unknown, rejected or
uncertain login outcomes require readback and retain their action fence.
This recovery stays outside the order hot path; saved credentials and routine
CAPTCHA do not by themselves require a new user confirmation.

`unlock-keychain --acknowledge-local-passguard-input` is an explicit
single-attempt local capability. It may read only the fixed
`xiaocao.foundersc.quant.trade` item, pass the secret on stdin, bind the page to
the masked Keychain account, and press the unique unlock confirmation once. A
custom-drawn confirmation may use only the helper's bounded
secure-field-relative guard and process-targeted Return when no unique AX button
can be pressed; keep the user's foreground keyboard target unchanged and require
account-bound trade/query readback. If Founder itself owns keyboard focus, require
a quiet keyboard before setting the field and again before confirmation. A
recognized broker password-error dialog is a recorded attempt, not a reason to
submit the secret again; acknowledge the exact dialog and diagnose focus or
credential state before a separately authorized attempt. It
has one pre-secret exception: the helper may dismiss a uniquely matched stale
password-error sheet only when both password_action_attempted and
confirmation_pressed are false, its exact known text/control geometry and
account are bound, and the same unlock target is proved after dismissal.
Record that dismissal separately; this does not clear a previous uncertain or
confirmed password attempt. Such a proved no-action dependency is locally
recoverable without asking the user.
must never print, log, persist, return, place in argv, or place in environment
the raw account/password. `unlock_unproven` is terminal for that attempt and
must not be retried automatically. Before setting either login or in-session
trade password, the helper replaces the secure field with an empty value and
proves that empty readback. The receipt records only the masked account binding,
whether clearance was proven, a fixed failure category and a parsed remaining
attempt count. `trade_password_incorrect`, exhausted budget or account lock is
durable failure evidence; it never triggers another unattended attempt.

Treat `screen_locked` as a machine-state blocker distinct from the broker's
`authentication_required`. An unavailable lock-state readback is fail-closed.
Never inject the trade password while macOS itself is locked.

Provisioning is human-only through
`scripts/configure_foundersc_trade_keychain.py`; never run that command from an
Automation or without the user's action-time approval.

## Current contract

`FounderscNativeAXBrokerAdapter` is the active App-only Book-B route. The Swift
helper is still a bounded transport, not an independent capital authority. It
provides:

- exact AX code/price/quantity set and readback, with a unique submit control;
- one Return from the exact quantity field, followed by one focused-dialog
  native `确定/确认` action; never repeated Return/Y retries;
- exact submit/cancel success-popup acknowledgment and broker order-id parsing;
- local macOS Vision OCR for positions, today orders and today trades, with
  account-bound funds values read from the same `资金股份` positions capture;
- full-query and buy/sell surface navigation bound to one masked fund account;
- exact-row cancellation with unique checkbox visual-delta proof and one
  cancel/confirm action; when the side token alone is low-confidence, the exact
  order-id/code/price/quantity tuple plus a unique two-character `入`/`出`
  suffix may provide the bounded side proof recorded in the receipt.

OpenCLI trading/view is sunset. The native route must not import, construct,
authenticate, query or reconcile through OpenCLI. `supports_submit=true` is
dynamic and requires helper version 8 or
newer, one unlocked account-bound App, the three native row-query surfaces,
the `资产/股票市值/余额/可用/可取` summary from that same positions capture,
an exact settlement-aware asset equation, strict cash ordering, exact prepare
and submit capabilities, and local reconciliation capability. The separate
`资金明细` tab is diagnostic only and must not gate submission.

All native adapter operations, including queries, share one host-user APP
session lock across threads, processes, state directories and checkouts. The
execution port holds it across probe/prepare/claim/submit/readback; account
locks precede APP locks. Raw Python helper calls use the same lock, inherited
by the native subprocess so it stays owned if its Python parent exits. Keep
market-data and KOL work outside this UI session.

The normal branch requires `余额+股票市值=资产` and
`0<=可取<=可用<=余额`. For a three-table account snapshot, the alternate
`可用+股票市值=资产` branch requires a positive same-day fill in that same
snapshot: SELL must satisfy `0<=可取<=余额<可用`, while BUY must satisfy
`0<=可取<=可用<余额`. Direction, price and quantity must be proven by the
exact today-trades row; a cancel or opposite-side fill cannot prove a fill.
Operating Contract §4 also recognizes pre-fill BUY reservations: current
working/partial orders with unique IDs and positive unfilled limit notional,
covered by the reported balance-minus-available reduction, can explain that
strict BUY-shaped cash branch. Preserve its order IDs, principal and reported
reservation difference; do not infer a fee rate or manufacture a fill/NAV.
Full recovery probe, snapshot and lifecycle apply the same reservation proof. Legacy allocation
facts may fall back to the same strictly reconciled three-table pending-BUY
reservation proof when the normal balance equation fails. Persist that snapshot,
use only net available cash, and preserve independent Book-B NAV/exposure/batch
limits. Do not cancel, retry or adopt unrelated orders to reconcile the difference.
Persist
`asset_equation_cash_field` as `cash_balance` or `available_cash`. If neither
branch closes exactly, or its ordering fails, the snapshot remains invalid;
never infer or calculate a missing broker summary field from position rows.

Native quantities must be exact positive integers. BUY remains restricted to
100-share board lots; SELL may use the exact broker-proved owned-lot remainder,
including a sub-100-share odd lot, and may never round or truncate it. Across
partial fills and a controlled replacement, `ExecutionReceipt.fill_price` is
the plan-level cumulative VWAP. Ownership evidence records each delta from the
difference in cumulative fill notional; a conclusive CANCELLED receipt with a
new positive cumulative fill is therefore still an ownership write. If that
local write fails after a terminal broker receipt, replay may repair only the
idempotent ownership row and must not query, cancel, or submit at the broker.

OCR validation is structural, not a two-identical-frame vote. Each capture must
prove the expected table headers, row geometry and exact critical numeric
shapes. Vision's returned token-array order has zero authority for a funds
summary: accept a complete embedded label/value token, or pair each label only
with the nearest numeric token to its right on the same visual row. A missing,
low-confidence or geometrically ambiguous value remains unproven. Stock names
are non-authoritative. Before submit, persist the complete set of visible order
ids and require zero pre-existing exact
`code+side+price+quantity` matches. After the one click, accept only one new
exact tuple with a new numeric order id (the bounded counter-success notice
exception below may acknowledge before the grid refresh); bind trades by
`order_id+code+side`, enforce cumulative fill `<= requested`, and map broker
status explicitly. Malformed/ambiguous fields or an unknown status become
UNKNOWN with `retry_allowed=false`; take a targeted fresh read only when the
first parse is structurally invalid, never to manufacture agreement.
The only bounded today-orders fallback is on that second read: the low-
confidence critical-header set must be a non-empty subset of `成交数量` and
`状态说明`; every uncertain row must have a blank/zero fill and a known
working/cancelled/rejected status; an independent today-trades query must
prove its per-order traded quantity is also zero. Other rows may contain fills
only with native per-cell confidence at least 0.50 for every required order
header and exact quantities in the independent trade table. Missing confidence
evidence on a nonzero row fails closed. Persist the bounded
headers and mode in locator evidence. Baseline and post-submit/recovery modes
must use phase-separated fields so a later strict or bounded read cannot
overwrite the durable baseline proof. Any uncertain nonzero fill, unknown status, other
low-confidence field or cross-table mismatch remains fail-closed.
Persist the baseline order ids and durable claim id so a lost submit response
can recover across restart only from one exact new-row delta. Missing durable
context stays UNKNOWN/no-retry.
Read-only prepare neutralizes the security code once before clearing dependent
price/quantity fields, allowing the code-triggered quote callback to settle first.
Retry dependent fields only when necessary; never rewrite the code and retrigger
that callback. Require three readable neutral samples at 100 ms intervals.
Programmed waits total 400–900 ms, with a three-second polling budget including
AX calls; an in-flight native call may finish after that budget. A nil/locked
read or malformed numeric residual never proves neutralization. Persist raw
values, read/write success and quiet samples. Unlock readiness also polls for
at most three seconds and requires the original process, unique observed account,
no secure field and no broker error. The adapter then independently reads readiness
at most three times (0/0.25/0.75-second delays); these reads may recover a slow
refresh after the single confirmation, never send another password or Return.
The durable attempt fence clears only after that fresh account-bound readback.
Each attempt has a UUID, stage, bounded structural window/focus snapshots and
timing; no field contents or window titles are recorded. A failed or interrupted
confirmation never authorizes a second confirmation. Transport/build timeouts are process
watchdogs, not fixed UI waits.
Normalize broker numeric cells by field and locale: a Vision decimal comma
such as `17,3900` is 17.3900, while grouping commas such as `54,528.94` must
remain grouping separators. Preserve a validated success-popup order id plus
the native action/result evidence even when the order grid has not refreshed.
Immediate self-heal may retry only native reads and exact reconciliation for
that same durable submit claim. Standalone pre-submit probes and batch preflight,
account/allocation/lifecycle reads use a bounded whole-snapshot retry after transient parsing, time-evidence, strict
asset-equation, or cross-table failures. The retry never relaxes an invariant
and records `actions=native_readback_only`, attempt count, failure codes, and
whether recovery occurred. A retry may reset a sticky query surface through
ordinary order-surface navigation without populating any field; if the normal
five-minute trade lock appears mid-read, that reset may use the fixed Keychain
unlock once and records `surface_resets`. Structurally unproved read-only
navigation or its transport timeout records `surface_reset_failure_codes` and
leaves only the original whole-snapshot read budget; it never authorizes
another click. Account/date mismatch and every broker write remain
non-retryable; exhausted read recovery fails closed. It must never repeat
Return, confirmation or submit.
Persist a separate cancel claim before the one external cancel action. If that
process stops or the response is lost, the same order id becomes readback-only;
never issue another cancel click from the existing claim. Apart from the two
bounded proofs above, low-confidence holding-number cells may be reread from the same audited cell
at 3x scale only when the new OCR meets the original confidence floor and
strict numeric comparison agrees with the initial value (four-place decimal
comma is permitted only for current price). An existing `委托价格` token with
malformed numeric syntax, such as `0.，5500`, may instead be replaced only by
high-confidence OCR reads of the same audited price cell at 3x and 4x when at
least one is a valid price and every valid result agrees numerically. One valid
and one invalid read may proceed; conflicting valid prices stop. The Python row validator
must then accept the full table; otherwise stop before any write. Valid price
text and all other order identity fields stay unchanged. Other critical OCR cells below the confidence floor and
malformed side text fail closed after the single targeted reread. Every
post-click outcome must separately preserve helper status, the helper-reported
click fact, exact click proof, confirmation state and selection proof mode even
when final broker readback stays UNKNOWN.

Do not infer capital permission from app unlock or `supports_submit`. Submit
remains owned by `trading_execution.py`, requires persisted intent/durable
claim and both `safety.py` real-capital conditions immediately before the
single action. Exact cancellation is implemented; automatic replacement stays
disabled for this adapter. A client restart
with CAPTCHA remains the slow recovery plane and may require bounded visual
assistance; the normal five-minute trading lock is recovered once from the
fixed Keychain item.

For `MacBook-Pro-6.local`, use the registered Codex Remote project at
`/Users/xuanyue202/Documents/project/xiaocao`, pull with `git pull --ff-only`,
then run `remote-bootstrap --table-audit`. Keychain and Accessibility state are
machine-local and are never transferred through Git. A green Remote device is
not runtime readiness; only the fresh bootstrap readback is.

Full operator/design documentation: `docs/FOUNDER_NATIVE_AX.md`.

For offline reliability work after the terminal outcome, run
only during the APP test window: Asia/Shanghai weekends, or weekdays before
09:00 / 11:30 <= time < 13:00 / from 15:00. Weekday 09:00–11:30 and
13:00–15:00 forbid APP-specific offline regressions, APP rehearsals and manual
stress tests. New pytest cases
use `app_simulation`; ad-hoc native CLI testing must set
`XIAOCAO_APP_SIMULATION_TEST=1`. Do not bypass this through production entrypoints.
Leave enough time for cancellation before 09:00 or 13:00; at the cutoff start no further
test APP actions, retain receipts and resume the same test run outside the
blocked window. Production trading/reconciliation and necessary fault repair
remain on their production rules. The offline regression command is
`PYTHONPATH=src .venv/bin/python scripts/test_foundersc_reliability.py`.
For a full offline regression, use the two-worker command in
`docs/TESTING.md`; keep the coverage runner serial so its report measures the
executed code. Focused urgent-repair checks remain serial and scoped.
For an explicitly authorized APP-server simulation rehearsal, read the manual
runner section in `docs/FOUNDER_RELIABILITY_20260912.md` and reuse its durable
run ID after interruption. These engineering tools are outside the morning
hot path; the regular Automation still uses the existing strategy runner.

For continuous 2–5-order simulation acceptance, use the batch rehearsal in
`docs/FOUNDER_NATIVE_AX.md`. Reuse its run ID and arguments after interruption.
After cleanup is sealed, it only reconciles/cancels claimed orders and formally
closes proven unsubmitted intents. `acceptance_complete` means every intended
order obtained a broker ID and reached filled/cancelled; `all_orders_terminal`
alone may include skipped/rejected tests. Check final APP tables and funds,
not merely script exit. No extra morning test gate is introduced.
Read the focused submit-result AX text and its unique contract number before
acknowledging that dialog; the 2026-09-27 APP batch proved this path for five
consecutive orders, so OCR is unnecessary when AX gives exact text. The
engineering batch takes one full post-submit snapshot, then promptly attempts
exact-order cancellation; a transient read-only cancel probe may retry within
the same batch. A persisted cancel claim only reconciles, never clicks again.
If the first run is not fully terminal, reuse its exact run ID with `cleanup`
until every test order has an APP terminal row. Production morning polling is
unchanged. See `docs/reviews/2026-09-27-native-app-simulation-validation.md`.

On multirow tables, a lone OCR `O`, `o` or `◎` in 成交数量 may normalize to zero only
on the second bounded read, with zero execution price and independent zero
trades for that order. Preserve the raw character; identifiers, limit prices
and requested quantities never use letter-to-number correction. Python owns
the targeted reread (`--single-capture`), avoiding nested helper retries.
Cancel selection proves the target row's numeric identity and side, then
rechecks its identity after selection; unrelated status/fill confidence does
not govern target selection. Checkbox delta and final broker readback remain
required. A known popup order ID without full mapping still uses durable-claim
recovery constrained to that same ID.

An exception to uncertain-cancel reconciliation is a proven *unperformed*
attempt: `cancel_target_not_unique` or `cancel_controls_unproven` returns before any cancel action, with
all cancel/confirmation flags explicitly false. After exact active-order
readback, execution archives that attempt and creates a new claim for the
same order. New claims clear prior cancel evidence. Timeout, missing flags,
possible clicks and unknown outcomes cannot take this path; see Contract §4.

Failed reads retain the specific error code, dated table metadata and flattened
redacted cells within the execution evidence depth limit. A terminal cancel
readback clears cancellation uncertainty through either execute or cancel
recovery; a nonterminal uncertain cancel remains read-only.

Missing critical cells may receive one in-memory, enlarged Vision crop within
the audited cell geometry. Existing tokens are retained; recovered tokens must
remain inside that cell and meet the unchanged confidence floor. This is
read-only capture repair, not status or side inference from previous orders.

A nonempty low-confidence `成交价格` may recover only when its original text is
a valid positive price and both 3x/4x crops of the same audited cell meet the
original confidence floor and agree numerically with that original. Missing,
malformed or conflicting prices stay unproved; the full Python table validator
still decides account-snapshot admissibility. A later capture never repairs an
earlier EOD archive or authorizes business replay.

A non-empty low-confidence `成交数量` cell is reread at both 3x and 4x within
that same audited cell. Both reads must meet the original confidence floor and
prove the same nonnegative exact integer; a strict original integer must also
agree. Only the observed digits-plus-trailing-dot form is eligible when the
original is malformed; other formats, including locale quantities, stay unproved.
Missing, conflicting, fractional or malformed enlarged reads
leave the original token unproved. Never strip punctuation from `500.` or infer
the quantity from order status; the normal Python quantity and trade checks
still apply.


Calendar midnight alone does not prove an APP order-session rollover. Follow
Operating Contract §4 for clock-bound current-session cancel recovery and
monotonic, hash-chain-proven terminal restoration. Otherwise use dated history.

### Explicit server-closed rejection

An unlocked App does not prove that its server still accepts orders after close.
The 2026-09-16 test received an explicit closed-state rejection at 16:01. A hidden
rejection alert can also block all query navigation. The native recovery path
reads all App windows for only this exact known rejection, binds its visible
account/order tuple to the original plan hash and claim, persists the proof as
UNKNOWN, then acknowledges the informational notice on the next reconciliation
and terminalizes REJECTED. No new submit is allowed. Do not label this as an
accepted order or completed multi-order test; reconcile funds/positions and
resume remaining engineering acceptance in a later allowed, server-ready window.


### Bounded counter-submission hot path

For an entirely new BUY batch, the production CLI and rehearsal share
`submission_batch`: hold the account writer fence and native App session,
validate positions/orders/trades/funds and cancellation capability once, reserve
the whole immutable batch notional within available cash, and expire the local
observations after 60 seconds. At most five engineering plans are supported;
production selection remains at most three seats. Current account/form identity,
KOL restrictions, market guards and capital authorization still apply per order.
No full-grid query belongs between successful counter acknowledgements.

An exact native confirmed action plus the account-bound prepared tuple and unique
`委托已提交` success-notice contract number outside the baseline/earlier batch IDs
may prove ACK. Persist action/result and the claim binding. This is counter
acceptance only: `fill_observation_pending=true`; zero observed fill does not
prove zero actual fill. Full order/trade reconciliation starts after the submission
pass and remains mandatory. Missing/suspect success notices take the existing
exact table path, invalidate batch reuse and stop further fast-path submissions.
Existing claims/recovery, SELL and cancellation retain current-table checks.
Clear batch observations before reconciliation and on every context exit.

Report preflight duration, first-to-last counter acknowledgement duration and
their total separately, plus terminal cleanup. After the September 16 change,
offline behavior is verified; the new APP speed requires fresh 2/3/5-order
acceptance. Earlier 70.366/105.654-second runs used the old orchestration and are
not performance evidence for this path.


For a normal morning new-BUY batch, `scoped_buy_preflight` uses helper v11's
independent structural parsing proof. Account binding, full table structure,
all row codes/order IDs and this batch's code/side/price/quantity stay strict.
Only Book-B owned/current candidate positions require quantity/mark validation;
unrelated valuation and order-status/fill cells are outside this submission
proof. Buying power is the directly read available cash. Complete account
equations and order/trade reconciliation remain required after submission and
for recovery/SELL/cancel, using their existing ports. This route cannot certify
settlement or convert an uncertain earlier write into a new submit.

### Historical-query evidence boundary

History reconciliation accepts only a native `history_scope` receipt that binds
verified date controls to the requested exact day, the same timezone-aware capture
time, all pages and the complete row count. Post-capture row filtering, a requested
date or a visible empty table alone never proves coverage. The helper observes
the actual two date controls before and after capture. An exact requested date
sets both unique account/page-bound AX date controls, proves their readback,
commits each control through its unique AX-bound increment/decrement arrows
(this APP's advertised AX actions return attributeUnsupported), waits for the
actual changes with bounded readback,
restores both exact dates, then refreshes. AX assignment alone changes the
display without updating this APP's query model. Missing/ineffective control
arrows, unsupported setters or changed targets fail explicitly. The helper
selects the day segment first and revalidates unique arrow geometry,
account/window identity and Founder foreground before every click. A retained
year/month selection can clamp at the APP's maximum date. The requested date
itself never supplies coverage proof. The day step moves backwards first,
then restores, so the maximum date remains queryable. A positive capture can prove coverage when all rows match
that exact day, the uniquely observed total equals all fully visible parsed/AX
rows, and those rows fit the table and window. Empty captures remain incomplete
until a native response-binding witness proves query completion. Scrolled,
truncated or ambiguous captures also remain UNKNOWN, never absence or terminality.
Bind each history page's own date controls separately before exact reconciliation.
Keep
current query facts separate from the previous immutable event reference; preserve
original submit/cancel authority and every UNKNOWN/reconcile-only fence.
Execution receipts retain immutable credential-redacted capture artifacts under
`native-history-captures` beside the execution ledger. Read back the referenced
document hash and native/normalized readback hashes; normalized capture hashes
describe adapter output, never an unmodified native receipt.
