# Local capture completion gate

The local capture Automation already authorizes same-run diagnosis, repair,
validation and exact continuation. Its exit status reports work to do; it does
not prevent Codex from ending a turn. The project Stop hook supplies that missing
completion check.

The original `capture-local` entry writes a session-bound journal under
`output/live/kol_completion/`. It binds the exact Codex session, local Automation,
invocation, original item/capture and runtime directories. Later narrow commands
in that same session inherit this binding even when their shell did not inherit
the hour gate's environment. The journal contains safe progress and receipt
identities; there is no command for marking the task done.

At Stop, the hook checks responsibilities observed in this session:

- An agent repair requires the existing pushed validation and exact narrow
  resume lifecycle, plus its actual following result. Same-target refined
  diagnoses follow the coordinator's existing replacement semantics.
- Running continuation, structured input and uncertain side effects remain
  due. A poll deadline does not release an already-started download or upload.
- Handoff requires the original capture's hash-bound cloud `video_ready`
  capsule and a persisted authoritative same-ID/content/capsule/media GET.
  The local mailbox adapter verifies GET immediately after the immutable SEND.
  A retry of an already-sent object reads it back without another SEND.
- A not-ready or unpublished source can remain pending only with complete
  strict unbound capture evidence. An expired original uses the existing strict
  source/expiry validation. Human login, CAPTCHA, agreement and explicit policy
  boundaries remain human-owned.
- A catalogue ambiguity remains due unless the real reader proves an unbound
  live entry or equal list/detail names lacking a year. This is an external
  evidence gap, not an inferred date or completed capture.
- A dead original process can close through exact owned receipts. A primary
  sweep also needs its source and catalogue phases already checked; interruption
  before those phases does not prove full discovery.

If responsibility remains, `decision=block` returns a continuation reason to
the same Codex chat. Repeated Stop attempts repeat the check. A human Interrupt
releases that execution while preserving history and ignoring its late PTY tail.
Ordinary human follow-ups do not clear responsibility. Unrelated sessions have
no journal and are unaffected.

The hook is project-scoped in `.codex/hooks.json`. Preserve all user/system
hooks, the current Automation, its model and schedule. Do not use a new monitor,
global Delivery Progress enablement, a forged hook trust hash or a hook-trust
bypass to claim enforcement. New hooks must be visible and trusted through the
host's supported Hooks interface before they execute. `hooks/list` discovery,
trust, actual Stop continuation and natural unattended repair are separate
acceptance states. Test isolated premature Stop, completion, human boundaries,
crash recovery, exact GET rejection and malformed/busy evidence.
