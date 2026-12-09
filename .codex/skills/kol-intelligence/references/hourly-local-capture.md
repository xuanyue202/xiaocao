# Hourly Local Capture Node

> Current human-assisted mode: when private `native_share_bridge.json` has `playback_operator: human`, follow [human-assisted-playback.md](human-assisted-playback.md). The agent only prepares listening and launches the verified Caoliao entry once. All later WeChat UI is human-owned; do not run the automatic native instructions below. Keep the legacy activation hold intact.

Local node: WeChat capture, publisher discovery, upload, and credential-free
handoff. Its runtime checkout is `/Users/bytedance/coding/xiaocao`. Never create,
enable, or run this Automation on `MacBook-Pro-6.local` or from
`/Users/xuanyue202/Documents/project/xiaocao`; that host runs only the remote
sole writer and receives this node's credential-free capsules as external input.

## Runner and boundary

The Automation starts through one deterministic Beijing clock-hour gate. It does
not parse the cron schedule or list Codex tasks, OS processes, terminals, or
runners. The gate assigns the last ten minutes before an hour to the upcoming
Beijing hour: 06:50:00–06:59:59 uses the 07:00 lock and starts scanning immediately.
Other minutes use the current hour. The local coordinator uses the same slot for
its daytime admission and sweep ledger, retaining the gate-assigned slot across
startup/mailbox waits. Direct local invocations calculate their own slot. Event
timestamps and course replay
readiness checks retain the actual wall clock. The remote writer keeps its existing
time window. It exits with `hour_busy` when another invocation owns that Beijing clock
hour and otherwise holds the hour lock for the full runner lifetime. Within each assigned slot it has no
minute cutoff, so `HH:00` and `HH:30` schedules behave identically:

```bash
PYTHONPATH=src .venv/bin/python scripts/kol_automation_slot_gate.py \
  --lock-dir output/live/kol_automation_hour_locks \
  -- .venv/bin/python scripts/kol_daily.py capture-local
```

Run this command exactly once in an interactive PTY (`tty=true`) and keep stdin
alive for Browser/MCP JSON after `hour_acquired`. The gate uses a non-blocking
`flock`; it never enumerates or attaches to another task/process. The lock is
released automatically when the exec'd runner exits.
The normal handoff path does not inject a Codex task message or remote-import.

For one existing item, run
`PYTHONPATH=src .venv/bin/python scripts/kol_daily.py capture-xiaocao-item
--source-identity <identity>` in one PTY. Never schedule or widen it.

For an explicitly user-requested historical date range, invoke each exact
original-message identity with `capture-xiaocao-item --source-identity <identity>
--xiaocao-backfill-since <YYYY-MM-DD>`. This one-invocation authorization can
restore an unbound expired/baselined/superseded entry within that requested
range, verifies its original contact/time/token/hash, and retains existing
capture IDs and claims. It never resets completed or bound work, never applies
to `capture-local`, and never changes routine 72-hour expiry. Keep the same PTY
and downstream flow. A pre-existing standalone capture for that same original
message must be reconciled before creating another capture.

`capture-local` runs only `xiaocao_wechat_live` and
`wechat_official_accounts`; it never scans Lv, analyzes, publishes, or writes
Book. Do not substitute the remote coordinator.

New course discovery is inventory, not replay readiness. Apply the human-assisted
reference's replay-readiness gate before any bridge edit/proof/entry or human
playback notice. Known unstarted/live/generating courses remain pending without
launch. First opaque shares use its conservative Beijing checking windows
(morning publication: 11:00; afternoon/evening: 21:00), subject to announced later
sessions or known not-ready evidence. These times permit checking, never prove
replay availability. If the earliest check is within the ten-minute early-start
window, keep the same invocation and wait until the check time before any Browser
action or reply; recheck same-course evidence then. This does not interrupt an active download/upload or
the required same-process polling after a justified entry. A later continuation must
provide a usable Caoliao entry before asking the human to play: follow the
human-assisted reference's bounded entry restoration for an interrupted or premature
entry. Preserve the original successful dispatch and all IDs, use a separate
nonce/session-bound receipt, and never restart a capture or reopen on each poll.
A historical launch is not proof of a current visible window.

Since the human's 2026-11-04 instruction, primary mode is
`replay_catalog.acquisition_mode=recorded_course`. Read
[recorded-course recovery](recorded-course-recovery.md) for the emitted
`observe_authorized_recorded_course` Browser action. The previous fixed-room
workflow is [archived](archive/native-human-20261104.md) for explicit rollback;
unpublished recordings never trigger automatic Caoliao/live-room fallback.

For a reused fixed room that now shows another session, read
[recorded-course recovery](recorded-course-recovery.md) and inspect the configured
history catalogue before another unbound entry. A published independent recording
is the recovery lead; keep the original capture instead of waiting for that
room's next live session or guessing a media URL.

For a validated local `wechat_official_accounts` repair, use
`resume-source-repair --source-adapter wechat_official_accounts
--failure-fingerprint <exact fingerprint> --local-capture`.
The flag keeps the continuation on URL capture and mailbox reconciliation;
the unflagged command retains the remote inbox writer's existing behavior.
This also applies to `source_error/wechat_official_scan_incomplete` at
`wechat_official_scan`: validate the exact fingerprint with the registered
official-account source repair profile before the local continuation. A recovered
stateless probe alone does not close the coordinator's retained repair.

The coordinator locks only short ledger transactions. Source execution uses a
non-blocking slot per source, including narrow continuations. Browser/MCP/stdin
waits do not hold the ledger lock. `source_skipped_busy` with
`category=concurrency`, `code=source_busy`, `stage=source_run` means the existing
source invocation retains ownership; this sweep skips it and continues other
sources. Report the busy source without claiming a scan, completion, or an
Agent-owned repair. Do not rerun the hour gate or create a replacement capture.
Status/audit remain readable during source waits.

A retained capture repair must not starve metadata discovery. The local source
has a separate `discover` capability: under its existing source slot, it polls
the exact contact, persists each distinct original message, applies the normal
72-hour ungenerated expiry gate and reports fresh `discovery.scanned_at`,
`discovered_count` and `pending_items`. It performs no Browser/native/PAC,
download, upload or mailbox actions. `discovery.status=failed` is a failed scan,
never no-update; its diagnostic is separate from the original retained repair.
The original fingerprint/claims remain unchanged. Status includes this inventory.

Do not end by repeating only the old repair/expired item. Reconcile every newly
discovered pending original entry, then continue eligible exact items through
`capture-xiaocao-item --source-identity <identity>` one at a time, without another
hour gate or source-wide rescan. Each original entry is independent work, not a
replacement for the failed one. Existing native security, consent, source/media,
cleanup and transfer gates still apply. Report a concrete blocker if they prevent
capture; a saved inventory or offline code fix is not Handoff completion.

Native requests emit `input_deadline_at` (timezone-aware) and
`input_timeout_seconds`; the printed deadline and the actual monotonic input
budget start together before output. Reconcile the retained PTY before that
deadline; after timeout, reuse established same-item media/closure evidence in
the narrow continuation rather than repeating native activation.
Native identity/activation replies have a total 20-minute stdin deadline,
including partial JSON. A timeout releases execution ownership when the source
returns; it retains the original capture and claims and is Agent-owned repair,
not evidence of a Mac lock or a provider outcome. Semantic, upload and mailbox
inputs keep their existing lifetime; this bound does not cancel downloads.
The diagnostic is `category=input_error`, `code=native_playback_input_timeout`,
`stage=native_playback_input`; keep the same-item continuation after repair
validation. Reconcile the retained PTY before native launch if entry repair has
consumed the input deadline; a saved bridge target does not keep stdin alive.
Older timeouts recorded as `code_error/unhandled_source_exception/source_run`
retain their original fingerprint. Validate its pushed repair through the
repository-owned source-run profile before the narrow continuation; do not
rewrite the old failure or rerun the hourly gate.

If Computer Use actually reports the Mac locked at native activation, return
the `activate_xiaoetong_mini_program` request's same action/subscription and
`page_state=mac_locked_manual_unlock_required`,
`activated=false`, `media_request_observed=false` before ending the turn.
Do not leave the runner waiting on stdin after reporting this user boundary.
The source records the unlock blocker and exits its input wait; other sources
can continue. After unlock, continue the same subscription/capture, never create
a replacement.
The read-only `resolve_xiaoetong_page` identity resolver does not require an
unlocked UI; keep its existing identity response contract.

During rollout, `legacy_coordinator_busy` means an already-started old runner
still owns the former global lock. New code returns this state immediately and
does not read or append its in-progress ledger, or overlap that old writer.
Status/audit return this diagnostic without pretending to have read a snapshot.
It is not an indefinite lock wait or a reason
to delete the lock, inspect its owner, or start another sweep. Updated code does
not change a process that was started before deployment; preserve its exact
identity and handle its lifecycle separately from code validation.

Report `category`/`code`/`stage`; prefer newest browser-critical, then
`playback_activated`, then oldest `handoff_ready`. Never duplicate an arm.

An active `downloading` or `upload_claimed`/`cloud_handoff` wait is nonterminal
and must not end the task. The runner follows these stages in the same PTY;
do not kill it when the initial JSON says `waiting`.
Keep the same `capture-local` process alive until `cloud_handoff_published` plus
LiangHuiMCP `created|already_present` (`Handoff完成`); do not rescan or create
another claim.

A retryable `source_temporarily_unavailable` after an `awaiting_playback` wait
reuses the same capture/job and next 20-minute deadline; binding, ledger, or receipt
failures alone enter source repair.

Native activation must report the observed failure instead of hiding it as
`unknown` or a provider wait. Use `password_input_incomplete` for a proved
partial course-password input, `native_bridge_target_unverified` when the
editor target cannot be verified, `native_bridge_policy_denied` after an
explicit policy denial, and `native_window_input_unavailable` when reviewed
window recovery still cannot dispatch input. `password_required`, `unknown`,
and unqualified `mini_program_waiting` also require same-item diagnosis.
These become `input_error/<specific code>/native_playback_input`, retain the
exact subscription/capture and enter `repair_required`; they have no provider
deadline. A policy denial still prohibits bypassing that action or changing
tools to evade it. Report that exact external boundary if it remains unresolved.
Only observed `waiting_to_start`, `live`, `replay_generating`, or a genuine
`source_temporarily_unavailable` may use the playback provider-wait route.
Do not infer that the replay was not ready from a failed entry or input.

After `cloud_handoff_published` process death, do not rerun the full sweep; run:

```bash
PYTHONPATH=src .venv/bin/python scripts/kol_daily.py capture-xiaocao-handoff
```

It dispatches only ledger-bound `handoff_ready`; never scan or re-upload.

For an official handoff missing creation readback, reconcile its mailbox message,
then run once without a full sweep:

```bash
PYTHONPATH=src .venv/bin/python scripts/kol_daily.py capture-wechat-official
```

Never schedule it or run before remote ambiguity clears. Use Browser, not
Computer Use; only `wx_channels_download` owns video bytes. Before upload read
[opencli-baidu-netdisk-upload.md](opencli-baidu-netdisk-upload.md).

## Before ending a run after a failure

The project [completion gate](../../../../docs/agents/local-capture-completion.md)
checks the original session's runtime responsibilities before Codex Stop.
Its continuation reason means keep diagnosing, repairing and narrowly resuming
this task. A shell return, a future transfer poll or a written completion
summary cannot close it. Preserve the original journal and business ledgers;
do not disable the hook, clear state or repeat the hour gate to exit.

Read business state and bound receipts, not the shell exit code. The coordinator
can exit 0 with `health=degraded`, `status=waiting`, and
`writer_progress.status=repair_required`; that means the invocation returned,
not that the Agent's work finished. `user_action_required=false` is never a
reason to say “no user action needed” and leave an Agent-owned repair unfinished.

For any unfinished item, keep working through diagnosis -> repair -> scoped
regression -> commit/push -> exact repair validation -> same-item continuation.
A source/skill instruction to stop ambiguous input prohibits that input; continue
read-only diagnosis and repair. Repeated failure of the same inspection is not
exhaustion of all safe recovery. Establish which identity assumption failed and
whether attachment was reached before choosing the continuation.

For a known upload item, retain its subscription identity, capture/source IDs,
Netdisk job, file hash, original failure diagnostic and claim. Validate the exact
fingerprint with a full pushed commit SHA and its `Repair-Fingerprint` trailer.
Then use the reviewed same-job upload recovery and
`capture-xiaocao-item --source-identity <original identity>` in a retained PTY.
A generic `xiaocao_wechat_live:source` resume can select an older replay: it is
not a substitute for a known item's continuation. Never activate that unrelated
replay to make the repair command appear successful.
If the retained coordinator failure has only that legacy adapter-wide surface,
pass `--source-identity <original manifest identity>` to `resume-source-repair`.
It narrows that surface to the exact item without discovery; an already exact
stored surface remains authoritative. Reuse current same-item native evidence
without another activation when reconciling an unresolved native outcome.

End a repaired local item only after media acceptance, exact cloud receipt,
mailbox `created|already_present`, and authoritative same-ID/hash readback, or an
observed irreducible user/external blocker after available safe diagnosis.
Report `pending` as local `Handoff完成` with remote work still pending; the existing
mailbox reconciliation owns subsequent readback. Never call it `全部完成` without
`acked`, and never end at a launch, download, source-code fix, or upload claim.
Record the actual stopping condition and its evidence in Automation memory.

The local CLI returns nonzero `action_required` for an unfinished repair,
reconciliation or human action, with `required_actions` naming the exact item,
owner, stage and next action. This is the entry to the repair loop, not the
run's completion. Resolve Agent-owned faults in this invocation. When safe
diagnosis establishes an irreducible login, permission, agreement or decision,
present one Codex input request with the concrete page/action and consequence.
Keep it pending until the human answers; release the idle runner's guardian
through its bound response first. Use the existing operational notifier and
exact blocker key to deduplicate provider-login notices. Do not fabricate a
display receipt or turn an internal fault into a request that the human debug it.

A changed mini-program share token is not a changed recording identity.
Follow the recorded-course SOP's exact same-message catalogue anchor before
effects. A true binding failure returns `recorded_catalog` repair progress;
it is not `recording_not_published`. Repeating the failed inspection without
testing its binding assumption does not satisfy diagnosis.

An exact item recovered through `capture-xiaocao-item` can already be completed
while the coordinator still retains its earlier repair fingerprint. Verify the
same item's capture acceptance and mailbox readback first. Close the coordinator
lifecycle through the pushed, fingerprint-bound repair validation and
`resume-source-repair` when its code repair applies; the native narrow handler
must pass the exact item to `xiaocao_wechat_narrow_resume`, never an adapter-wide
scan. The completed item returns `already_completed` without activation, download,
upload or another mailbox send. Preserve the earlier failure; do not clear ledgers
or use another hour gate to reconcile it.

## WeChat and Xiaoetong gate

The 2026-10-26 human scope is Xiaocao first; Liuguan is paused by moving its
private shared-enabled descriptor aside, preserving its bytes and catalogue.
Do not restore that descriptor, initialize Channels, sweep publishers or run
Liuguan ASR during this Xiaocao recovery. Existing downloader tasks retain IDs.
An observed WeChat security/login screen interrupts the current native attempt,
not the entire capture project indefinitely. Stop input, restore this attempt's
PAC and retain its original claims. After human login confirmation, continue
the original item under the existing capture authorization and verified route;
do not require protection-root-cause proof or a changed route. No unattended
retry while login is pending, no consumed-ticket reuse, no duplicate uncertain
effects, and no bypass of an explicit policy denial or separate human stop.
Capture the runtime/entry/PAC/atomic trace described in native-share-bridge.md.

Scan only `福利官小花四-刘丹（执业编号:A0380125080026）` via local `wechat-cli`;
baseline older links on first initialization, reuse the singleton sniffer and
preserve pending entries independently. New links must not supersede distinct
missed sessions. Explicit capture-xiaocao-item can restore a legacy superseded
unarmed entry within 72 hours; expired entries remain terminal.

Native message discovery accepts the reviewed `#小程序://鹅直播/<token>` and
`#小程序://见势擒龙团/<token>` entries, preserving the original application name,
token, contact and publication time. A brand native share uses the reusable
Caoliao bridge in [native-share-bridge.md](native-share-bridge.md), reached through
the native-stage reference; the exact original share is its target. Do not
require a visible chat card for that route or convert its token to a guessed
HTTPS link or Scheme. Goose's original-message route remains scoped to its
currently unique visible card.
For the brand bridge, prepare and verify the saved original target entirely in
the bound Browser editor before any native WeChat read, screenshot or menu
selection. Only after Browser verification and same-capture sniffer/PAC checks
does the fresh entry lead to the reviewed native actions. Captured-course
cleanup skips Browser preflight and launch; preserve all existing claims.

Also run stateless `subscription-updates --within 48h` for exactly:

- `刘少狙击营` (`kol-liushao-jujiying`)
- `A也叫艾利克斯` (`kol-a-alex`)

Repeat `--publisher`, require `failures=[]`, baseline old articles, and persist
only stable identity, metadata, normalized URL, and hashes. Never fetch locally.

The only Xiaocao playback route is the native WeChat mini-program. Direct-H5
playback/login code and its SOP were removed; historical evidence remains in
Git and ledgers. H5 must not be used as a download fallback.

Use `--xiaoetong-only`; apply `/proxy.pac` only while the service is healthy.
Keep WeChat login/security domains DIRECT and disable the PAC when stopping.

On `daily_browser_input_required`, keep stdin open in the same process and return
the requested credential-free JSON to that PTY.

Before native launch resolution, `resolve_xiaoetong_page`,
`activate_xiaoetong_mini_program`, or continuation/acceptance of an existing native
capture, read [hourly-local-native-capture.md](hourly-local-native-capture.md)
completely. This stage reference is mandatory for resumed jobs too: it owns
sniffer readiness, verified launch, exact-source media binding, and post-download
cleanup/receipt acceptance. No-update discovery needs only this entry reference.

A user request to prepare but wait for confirmation is an execution gate: keep
the Automation PAUSED and run offline checks only until explicit confirmation.
`Handoff完成` is not remote `全部完成`; report each from its actual bound receipt.

If the native WeChat client visibly says phone login is required, report
`wechat_client_login_required` with `activated=false` and keep the same
identity/job. This is not a Xiaoetong account-login or course-password state.
Send one deduplicated user action even from `resume-source-repair`.
For an observed security-relogin recurrence, stop this attempt and restore its
capture PAC. Retain the original IDs and claims while the human restores login;
no unattended entry retry is permitted while login is pending. A fresh human
login confirmation permits same-item continuation through the verified route
under the existing Xiaocao capture authorization, with fresh target/readiness/
frame evidence and a new one-dispatch entry. No changed route or root-cause
proof is a prerequisite. Separate human stops and explicit denials remain.
Never attribute protection to whichever menu/screenshot happened to reveal it.
Native action evidence follows the bridge reference: label steps, separate
input/readback calls and export the exact current rollout slice with
`scripts/kol_native_action_trace.py`. Open → Allow uses the reviewed
`native-course-atomic.md` exception in one
CUA invocation with durable per-action subevents, then exports the real enclosing
call; other native actions keep separate input/readback calls. An explicitly authorized changed diagnostic
rerun may take its one authentication baseline after Browser verification and
before PAC/entry; a fresh login/security boundary stops entry issuance.

`密码666` text is not a visible gate. Do not inspect cookies, storage, or
credentials. `awaiting_playback` keeps identities and rechecks at the next
20 分钟 boundary; never replace the job. Later stages need no Browser.

Native consent pages use the native reference's C1–C3: handle non-binding
privacy notices automatically, and execute a service-agreement confirmation
once the user confirms that current action. Return `mini_program_consent_required`
only when confirmation is still required; do not misreport a phone-login failure.

## LiangHuiMCP handoff

On `daily_lianghui_mailbox_input_required`, keep the process alive and call the
named LiangHuiMCP operation with exact `arguments`:

- `send_mailbox_message`: one compact JSON line with `operation`, `outcome`,
  and authoritative `receipt`.
- `get_mailbox_message`: one compact JSON line with `operation` and the exact
  structured message as `message`.

Never reconstruct receipts. Send credential-free metadata/hashes only, no local
paths or bytes.
The connector's unchanged structured send envelope (`outcome` plus `receipt`)
is also accepted: the runner derives only the missing wrapper operation from
the receipt's exact operation. Explicit conflicting operations, hashes and IDs
still fail validation. This never authorizes another send after a lost receipt;
reconcile that same mailbox message first.

`send_mailbox_message` uses mailbox `kol.handoff`, type `xiaocao.kol_handoff`,
schema `1`, and the same `handoff_id` as message and correlation IDs. Only
authoritative `created|already_present` with the exact hash is `Handoff完成`;
no remote task discovery, task selection, or `send_message_to_thread` participates.

Subject is `[视频] <media_basename stem>` or `[文章] <exact article title>`;
generic `[视频] 小草直播` fails. Never rewrite arguments or a created message.

Next sweep, `get_mailbox_message` reconciles exact mailbox ID and same
`handoff_id`: `pending` is `Handoff完成`; bound `acked` is `全部完成`. Ambiguity
authorizes no new ID/content; reconcile then retry the same idempotency key.

## Local schedule

Codex Automation is the scheduling authority. The current verified local capture
task uses this Beijing cadence; do not restore the older every-20-minute schedule
from historical instructions:

```text
RRULE:FREQ=DAILY;BYHOUR=7,11,21;BYMINUTE=0
```

Use Beijing wall time; omit `DTSTART`/`TZID`. The local daytime window admits
06:50 starts as the 07:00 batch; earlier starts remain outside the window. Reopen a
changed Automation, verify next run/no duplicate, and never alter the remote writer.

The append-only local ledger resumes only unfinished capture/upload/handoff
work. A restart or replay reconciles existing claims and never repeats a cloud
upload with an uncertain side effect.

## Expired ungenerated entries

An exact old repair may close as `content_terminal=expired` only after pushed
fingerprint validation and a same-original narrow resume that rechecks the
cached message identity, the recorded 72-hour expiry and the complete capture
ledger. Damaged/truncated records or any historical media, partial-recording,
download or file binding prohibit that terminal proof. Preserve the original
failure and expiry; this closes stale repair bookkeeping, not media/Handoff.
Explicit human exclusions keep their no-source-read fast path.

User policy: skip entries older than 72 hours that still have no observed media.
The subscription expiry gate retires unarmed or ledger-proven unbound idle waits
as `expired`, retaining identity and receipts. Never launch an expired entry or
report it completed. Bound source jobs, media candidates, downloads, uploads and
handoffs remain subject to exact-job reconciliation, not age-based deletion.
Provider failure is a hypothesis unless independently verified.

A direct human decision to skip an already expired, unbound original supersedes
an earlier dated-backfill range. After exact unbound capture/claim readback,
`subscription.exclude_expired_backfill(identity, user_skip_authorized=True)`
appends that exclusion without deleting the item/history, changing its capture
or touching the shared singleton. A later dated-backfill invocation cannot
silently restore the excluded original. Exact narrow resume returns `expired`
with `already_completed=false` and zero effects. If this item retains the
coordinator's old failure, use applicable pushed fingerprint-bound validation
and exact narrow continuation to reconcile that real terminal expiry; do not
claim media/Handoff or that a user skip proves native input was repaired.
Never retire bound downloads/uploads or stop another capture to record a skip.

The independently observed evening title `抽平板电脑｜大师班回馈专场` is supported only when downloader and same-capture merchant titles match under the existing narrow formatting rules and the merchant date/evening session matches the original publication. This is one exact title, not an equivalence to the old evening title or other giveaway wording; finite media and merchant/media lineage remain mandatory.
