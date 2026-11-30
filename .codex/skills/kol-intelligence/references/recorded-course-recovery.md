# Reused room: recover a recorded course

Primary local Xiaocao workflow since the human's 2026-11-04 instruction. The
[previous fixed-room workflow is archived](archive/native-human-20261104.md).
The private `replay_catalog.acquisition_mode=recorded_course` selects the new
runner branch; missing/ambiguous/unpublished recordings stay pending, without
falling back to the reused live room. A new direct instruction is required to
switch back. Keep the existing schedule and sole remote post-Handoff writer.

The normal hourly retained runner now emits `observe_authorized_recorded_course`
after its replay-check time and unique catalogue match. Handle this in the SAME
PTY using Browser, not by launching the standalone helper. Return the exact
`action`, `subscription_id`, `status=observed`, fresh observed `candidate_id`, finite
`player_duration_seconds` and `player_left=true`. Require fresh exact merchant and
finite-HLS responses after the observation boundary. A retained candidate can
keep its first-seen time, while a URL refresh can create a new ticket candidate
for the same file; preserve original bindings and prove any ticket alias separately.
If the exact recording redirects to the Xiaoetong/eLink account-login surface,
immediately return the same `action` and `subscription_id` with
`status=account_login_required`; omit media fields. This is an observed human
authentication boundary, not a native-input timeout or failed recording. The
runner must preserve the original capture and release its network guardian
without waiting out the 20-minute input deadline.
The standalone helper below is only for a reconciled idle
same-original repair with no active capture runner.

## Scheduled discovery from the course list

The website-origin queue is enabled by a reviewed local
`replay_catalog.catalogue_discovery_since` cutoff. Use the current
`capture-local` slot and never start a duplicate source runner. The first
Browser action is `inspect_recorded_course_session` in the existing OpenCLI
`xiaocao-recorded-course` Edge profile. Read the exact configured course page.
If the course preview requires joining, use the existing normal navigation
once. On a genuine login page leave the WeChat QR code in Edge for the user.
The user only scans. Return to the same course and reply with exactly
`action`, `subscription_id`, and `status=course_list_ready` after reading
back the list. If the user cannot scan within the current input wait, return
`status=account_login_required` with the same action and ID. A changed layout
or OpenCLI transport error alone is neither a login page nor an empty catalogue.

The runner reconciles exact course and resource IDs with existing captures,
then uses the same `observe_authorized_recorded_course` request for each
eligible exact video. The listener must be armed before visiting the player.
The page's lack of a download button and the anonymous `is_drm` metadata
field do not establish the result of the existing authorized listener path.
Prove entitlement, the exact catalogue/detail/play mapping and finite media
through the existing checks before advancing. The directory date and observation
time are kept as separate facts. If a list title omits the year, the same
resource's detail may supply it through the matching versioned merchant
filename. Keep both titles and verify the filename again during entitled
playback. A newly observed, ambiguous or split title remains a concrete pending
item until its exact resource can be verified.

When transfer access is unavailable, validate one explicitly selected
resource and date with `capture-xiaocao-item --xiaocao-catalogue-media RESOURCE DATE`.
Keep the same source slot and retained PTY. After a fresh entitled observation,
this command uses the existing download claim, validates the compressed media
and records listener cleanup. The result is a local media receipt. Continue the
same subscription identity for transfer once the normal adapter is available.

The deployed course queue can set `replay_catalog.catalogue_delivery_mode` to
`local_media` while the normal transfer surface is unavailable. Each sweep can
discover and validate new local media, and it reuses existing media receipts.
Report a new local validation as waiting for Handoff. Retain the file and its
capture identifiers for the original cloud/mailbox continuation.

Turn on website-origin sending only after confirming that the authoritative
remote writer accepts the date-only catalogue capsule. Its verified transcript
can be retained while publication-time evidence is unresolved. Never treat
the observation time as original publication or trigger decisions from it.
Use the normal OpenCLI Netdisk adapter and same-ID mailbox readback. Run the
existing U7 cleanup after exact cloud video readiness, before mailbox Handoff.
A later full local capture acceptance recheck requires the verified restored bytes.

## Browser transport recovery through OpenCLI

Codex CUA `native pipe closed before response` does not establish an Edge,
OpenCLI, account or course failure. Under the human's Nov5 repair request,
OpenCLI is an authorized Browser path for this normally entitled recording.
Check the pinned CLI's `daemon status` and `doctor` first; an extension connection
alone is not a successful page read. Reuse the connected Edge profile and a
single `xiaocao-recorded-course` Browser session. Do not restart the user's Edge,
copy a profile, inspect cookies/passwords, change extension access or bypass a
policy denial. Login, CAPTCHA and agreements retain their human action gates.

```bash
npx --yes @jackwener/opencli@1.8.6 daemon status
npx --yes @jackwener/opencli@1.8.6 doctor
npx --yes @jackwener/opencli@1.8.6 browser xiaocao-recorded-course tab list
npx --yes @jackwener/opencli@1.8.6 browser xiaocao-recorded-course state --window foreground
```

After reconciling old ownership, keep the exact `capture-xiaocao-item` or original
hourly runner alive in its PTY. The runner must arm listening under its network
guardian before Browser media requests. In OpenCLI, open the emitted `course_url`
(the entitled learning list with `app_id` and `sub_course_list_mode=0`) to obtain
fresh parent-catalogue evidence, then click the visible exact dated course row.
Use `recording_url` to verify the resulting `v_...` target. The human's Nov12
readback established that direct video entry can lead to an access warning
while the learning-list route reaches the playable recording. After login or
that warning, return to this exact list and select the same course; the warning
alone does not prove account entitlement was revoked. On this previously entitled
course, if its preview shows `加入学习` and selecting a lesson asks for it, click that visible control
once and inspect the resulting page. If it opens the Xiaoetong/eLink account-login
page, return `account_login_required` immediately and leave that course-specific
login page available to the human. After the human logs in, return to the same
learning list and re-identify the dated lesson; do not ask them to navigate or
play it. For moved or renamed controls, inspect the current visible page and
follow its normal course navigation, retaining the exact original and resource.
Actual login, agreements, payment, enrollment decisions and authorization gates
remain human-owned. A navigation click is not proof of enrollment or entitlement.
Reading only public catalogue
metadata or CLI connectivity cannot satisfy the entitled source/media contract.

Use `browser ... eval` only for safe DOM facts: `document.title`,
`location.pathname`, and video `duration`, `readyState`, `paused`. Never return
`currentSrc`, signed URLs, hidden inputs, storage or network ticket bodies.
Read the exact candidate ID through the existing credential-free downloader API;
the collector independently proves catalogue/detail/play/material/finite-HLS
lineage. Leave the player using `browser ... back`, then verify the same course
path and zero video elements. Return only the original request's exact
action/subscription/candidate/duration/player-left fields to the same PTY.
This changes Browser transport, not source/capture/task identity or acceptance.

If the pinned CLI transport fails, reuse only the transport checks, existing
Edge profile and at-most-once daemon restart from
[OpenCLI Edge recovery](opencli-edge-recovery.md) steps 2–4. Verify the emitted
course/recording path and collector evidence afterward; its Netdisk folder,
`/api/list`, saved-login and extension-permission steps do not apply to this
recording session. Retain the original claims and this section's human
authentication gates. It permits no WeChat UI operation. Netdisk upload
still uses the separate repository-owned adapter `site:baidu-netdisk`; this
Browser session's empty queue cannot reconcile an uploader effect.

Use when a fixed Xiaocao room now announces a later session or its original
replay has disappeared. Read the original message through the cached reader.
Stop the exact idle polling runner when the human asks to stop waiting; verify
its network guardian restored the owned PAC. Preserve the original item,
capture, entry claims and backoff. This is not a human course exclusion.

## Inspect the published recording before another entry

The private bridge may contain `replay_catalog` with `app_id`, `course_id`, and
`mini_program_token`. Configure it only from the same merchant's actual history
link and its read-back course page. It holds no account credentials. Run:

```bash
PYTHONPATH=src .venv/bin/python scripts/kol_replay_catalog.py \
  --identity <original identity> --inspect-access
```

This command only reads public catalogue/detail metadata using its own anonymous
session after revalidating the exact manifest identity/hash against the cached
original. It creates no capture, entry, download, upload or mailbox effect and
does not require the source slot. Its complete scan selects one dated early or
evening title for the recent original. `recorded_replay_candidate_found` is an
inventory match, not session/media acceptance. Keep the returned independent
`v_...` resource and duration bound to the original; a reused `l_...` room is
insufficient. Ambiguity, incomplete reads and schema failures remain degraded.

Fixed-entry notices explicitly saying to save this link for tomorrow are
navigation inventory, not that publication evening's recording. Classification
uses the narrow source header before its written recap; it preserves the original
and every claim. Only recorded mode skips an independently verified idle/unbound
inventory item. A configured `navigation_source_url` may identify the verified
history catalogue link when the raw message explicitly labels it
`历史直播回放点击链接学习` and includes exactly one same-message branded mini with
the original branded token. The merchant may rotate that share token: the exact
configured history URL, explicitly labelled in the same hash/time/contact-bound
cached message with exactly one branded mini-program, anchors the catalogue.
Preserve both the configured historical token and original current token; never
rewrite the original or accept a changed token from its name/date alone.
Inspection and media-proof collection revalidate the same-message anchor.
Generic or differently sourced URLs remain independent.
The human explicitly authorized a one-original exception for the 2026-11-25
evening recording. Its persisted authorization binds that original's identity,
message hash, capture, date, course, resource, title, duration and merchant
file name; its approval reference identifies the human response. Recheck the
original, current catalogue, entitlement and finite media as usual. This does
not authorize the exception for another date or a different recording.
The role may have a circled or decimal list prefix, such as
`②历史直播回放点击链接学习：...`; the prefix changes presentation only. It does not
relax the exact URL, same-message identity or merchant/course checks. A saved
navigation item is not a completed recording and never invokes the legacy
live-room identity resolver in recorded mode.

For the exact morning announcement template `盘前早盘+晚盘`, the cached original
may supply a unique 09:xx start in that same message. A uniquely dated `盘前`
recording with the full timestamped `YJ(...)` title is a candidate only when
its title date agrees and its title timestamp minus the reported duration is
within two minutes of that start. This is supporting session evidence, not a
claim about the platform's timestamp semantics or media acceptance. Preserve
the complete literal title and require the video detail filename to match the
catalogue title under the existing narrow formatting normalization, plus all
normal fresh entitled catalogue, detail, material and finite-HLS gates. Missing
or altered source evidence, title ambiguity, another same-session candidate,
different dates or durations outside the window remain unverified.

For a known original, read the exact two-minute cached history window around its
published timestamp with voice transcription disabled; require an untruncated
response and revalidate the message hash, contact and source token. This avoids
a wide 80-message read blocking exact-item recovery. Discovery remains separate.

Anonymous `is_subscribe=0`/`is_unlock=0` describes that anonymous session, not
the human's account. The human's Nov4 recorded-course recovery task authorizes
the normally logged-in history-course Browser path separately from opaque
native live-room entry. Keep WeChat UI human-owned. Do not infer entitlement
from anonymous metadata or decode protected tickets. This does not authorize
an H5 live player, automated login or bypassing course access controls.

Run `scripts/kol_recorded_recovery.py --identity <original>` in a retained PTY
after reconciling earlier idle ownership. It holds the source/network owner and
asks Browser to observe the exact independent recording through the normal
course session. Verify parent-course `subscribe=1`/`available=1`, exact video
metadata and dated title, finite duration and actual media requests. Return
only original identity, candidate ID, player duration and `player_left=true`
after leaving the player. The helper reopens merchant HTTP evidence, proves the
catalogue/detail/media mapping and finite playlist, and binds the SAME unbound
capture. It creates no replacement capture or download. Preserve all original
native entry receipts.

The detail's opaque `play_sign` must equal the actual play-response map key and
its material ID must match before using that block's media. Compare it in memory;
persist only its hash. Never borrow another block or export/decode the ticket.
Recorded-course media hosts are exact, not suffix-based. The approved set is
`encrypt-k-vod.xet.tech` plus the human-authorized `t-vod.h5.xed.plus`; the
latter is accepted only for this same merchant play-response route, exact
resource/material/file binding, finite HLS duration/segment proof and the
existing in-memory AES-128 key gate. Other `xed.plus` subdomains, lookalikes,
custom ports, HTTP, foreign source routes and extra headers remain denied.
If interrupted between source/candidate/manifest writes, resume the SAME proof
using `--proof-path <original saved proof>`; do not create a new observation.

After the helper exits and its guardian restores PAC, continue the exact original
with `capture-xiaocao-item --source-identity <original>` in a retained PTY.
Provider-issued tickets stay in singleton memory. The downloader validates the
observed finite recording, then normal cloud/mailbox acceptance follows. Use
`recorded_course_surface` acceptance; Browser observation is not WeChat playback
or closure. Keep the independent `v_...` resource/file ID separate from the
historically reused transport room. Code repairs need scoped tests and review;
never relabel a recorded source as a live source to bypass a guard.

If a backend repair loses the original in-memory ticket, preserve the bound
source/candidate/claim. Reconcile the complete provider task list first. Only an
unexecuted original claim may bind a separate fresh same-file ticket proof through
`refresh_recorded_ticket`; the new ticket candidate is an alias, not a replacement
capture. It must match original date/course/resource/file/material/path, and the
backend checks fresh merchant and finite playlist evidence independently. Never
retry an uncertain dispatch or refresh an already running task.

For an existing terminal 401/403 checkpoint whose original resume was already
consumed, the separately reviewed terminal-revision path may reserve a distinct
output for the same provider task only after complete provider reconciliation,
unchanged original partial/checkpoint evidence and fresh same-file Browser
proof. The original source, candidate, task, claims and incomplete bytes remain
unchanged. The backend holds the fresh ticket in RAM, reserves and checks the
new target, and marks the exact resume before provider I/O. Its dedicated start
path never pauses another task. The original task continues only after a durable
resume claim and exact provider readback; any uncertain preparation or start
stays claimed for exact reconciliation and is never blindly reissued. A fresh
merchant-issued alias may change between the two explicitly authorized recorded
hosts only when the exact encoded path, original resource, file and material are
independently proved; persist separate original and alias resource hashes. This
is not redirect permission: changed-path or cross-host redirects remain denied.
A backend
restart is protected by the source and shared lifecycle leases; no lifecycle
lease spans Browser input. Ordinary recording acceptance and cloud/mailbox
readback still apply before any completion claim.

## Stable acquisition route

Use the existing local schedule to inspect published history recordings after
source discovery and before restoring an unbound fixed-room entry. A missing
recording is not proof of deletion. When a recording is listed, resolve that
recording rather than opening the room's next session. Retain a new independent
recording's merchant resource, original date/session and accepted file identity;
then continue the existing finite-media, exact cloud and mailbox acceptance.

Getting the room ID before a live session does not reserve its future replay.
Capture actual merchant-ended/replay-ready evidence and file identity promptly
after the session if available; changing these schedules or recording live
streams requires a separately implemented and verified route. Existing
readiness and human WeChat ownership remain in force.

The 2026-11-04 comparison of 86 completed recordings showed multiple independent
file resources for one room. Regular CDN path shapes do not supply the next file
ID or access signature. Public downloader candidate APIs deliberately redact
signed queries. A bare-path 403 cannot establish deletion; use the singleton's
fresh merchant-issued ticket for an accepted exact recording. Neither URL
guessing nor copying a live-stream URL establishes a finite recorded source.
