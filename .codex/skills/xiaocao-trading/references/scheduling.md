# Codex automation scheduling

Read this file only when creating, changing or auditing Xiaocao schedules.

## Intended China-local cadence

- Shared rolling source reasoning: existing remote writer06:30/21:30 wakes, with07:30 source acquisition floor,
  immediately on the acquired-slot preparation obligation; Contract §1d and the
  rolling guide separate historical reminder uncertainty from source readiness.
  Both slots check and record preparation; independent of APP, no new Automation.
- Morning prerecommendation: wake 09:10 weekdays; capture gate 09:25:01.
- Book-B Founder live morning: wake 08:53 weekdays; formal preparation gate 09:00, independently of paper execution.
- Morning execution: wake 09:10 weekdays; calendar proof, then adopt the existing shared source preparation at the original freeze. No duplicate preparation; consumption gate09:25:01.
- Opening dense: 09:35, 09:45, 09:55.
- Sparse monitor: 10:25, 10:55, 13:25, 13:55 only. On the `/Users/xuanyue202`
  remote host, the remote writer is the sole KOL write ingress; cross-machine
  capture is only upstream capsule input and is never created or run there. The
  next sparse checkpoint consumes completed publication receipts. See
  `kol-trading-judgment.md` for claim, acknowledgement and owner-recovery rules.
  It never acquires 14:45 authority.
- Risk precheck: wake 14:18; business gate 14:25.
- Closing discipline: wake 14:38; business gate 14:45.
- EOD: wake 15:03; business gate 15:10.
- Weekly deep review: Friday 20:30.

The current desktop scheduler offsets single-minute recurring jobs by up to
five minutes in either direction. These wakes leave two minutes of startup
margin even at +5 minutes. Enter the original launcher immediately; Python
owns bounded wall-clock waiting before business effects and budgets. A late
dispatch is recorded as late; order validity remains independent of data wait.
Opening and sparse multiple-minute rules remain unchanged. A header-validated
sparse CLI poll waits in its original process when up to five minutes early;
the four business windows and their claim gates stay unchanged. Recheck planned
next-run times through Automation after updates, including actual local time.

## Daytime ownership matrix

| Stage | Sole business responsibility | KOL/source responsibility |
|---|---|---|
| Remote writer | Atomically publish reports, viewpoints, evaluations and relations | Sole full reader for new/changed report bodies; LiangHui is the semantic SSOT |
| 09:00 live morning | One native live runner, authentication probe, live current-applicability decision | Consume the compact viewpoint projection; never redo unchanged source semantics |
| Original producer (09:10 wake /09:25:01 capture) | Produce the immutable recommendation/freeze and exit | Read shared rolling brief for authority0 preview; no source synthesis |
| 09:25 paper execution | Keep the original paper shell alive and complete paper current applicability | Adopt the shared source brief with own binding; no repeated full preparation or APP-task wait |
| 09:35/09:45/09:55 opening | Protective paper/live checkpoints only | Consume an already-valid decision only; no context, model or publication work |
| 10:25/10:55/13:25/13:55 sparse | One owner-bound tick claim and paper/live checkpoints | Only the claim owner may adapt the compact projection when its fingerprint changed or the decision expired |
| 14:25 precheck | Protective paper/live checkpoints only | Consume an already-valid decision only; no context, model or publication work |
| 14:45 closing | Time-critical live close first, then paper close | Consume an already-valid decision only; no context, model or publication work |
| 15:10 EOD | Paper/live reconciliation, settlement and receipt audit | Receipt/hash linkage only; no report-body read, semantic dispatch or decision publication |

Codex scheduling does not substitute for these durable business owners. Every
repeated slot must either have a deterministic no-op/claim gate or be unable to
start the expensive supporting workflow by contract. A task ends when its own
stage is terminal; it does not stay alive to perform work owned by a later stage.

For ordinary recurring Codex cron automations, express China wall-clock time directly with RRULE `BYHOUR` and `BYMINUTE`. Omit `DTSTART` and `TZID`; never convert to UTC. Timezone-specific/DTSTART schedules use a separate reviewed path.

Codex Automation is the scheduling authority. Repository and `~/.codex/automations` TOML files are mirrors/runtime state, not activation proof.

When changing a schedule:

1. Update the existing named automation through the Automation interface/API; do not create a duplicate. A deliberately separate workflow stage such as morning execution has its own stable ID and is not a duplicate.
2. Re-open that automation through the same interface.
3. Compare displayed next-run cadence with the current local clock.
4. Refresh only the matching tracked mirror; preserve unrelated working schedules.

Completion requires the active task to be re-read and its next run verified. A TOML diff or syntactically valid RRULE alone is not completion.

The project automation `xiaocao-entry-clock-shadow` observes Book B entry timing with independent research cash at 09:17 and 15:17 China weekdays. Run `PYTHONPATH=src .venv/bin/python scripts/research_entry_clock.py --run` once per wake and retain that process. The morning reader waits for the original dated freeze and the 09:31, 09:45 and 09:46 points. The afternoon reader marks and settles its own T+1 shadow lots. Query `--status` for coverage and returns. Its registered protocol and funded accounts are in `output/research/entry_clock_forward/state.json`.

The same entry-clock process records the three supplier pool memberships at 09:27, 09:32, 09:47 and during the 15:17–15:32 afternoon window with an independent reader. Dated receipts under `output/research/entry_clock_forward/pool_observations/` compare the original opening freeze with prior-date and same-date afternoon membership. These observations measure when a list changes and have no eligibility or account effects.

Within each of those windows, after the membership reads, the reader records the current relay pool in supplier sort 37 order and requests its relay and 竞王 scores. Check `relay_rank_status` separately from membership coverage. Receipt timestamps identify when each response became available. A missing provider trade day is retained as null. Conflicting or invalid provider dates mark a score gap. Older receipts retain their original contents.

The same registered wake runs an isolated all-COLD relay study. A 09:32 natural relay ranking supplies the candidate, prior-board counts and independent peers. CSI300 and high/low peer price movements at 09:43 are sealed before the 09:46 entry point. Each cash, rank, index and rotation arm has 100,000 yuan under both cost assumptions. The cohort shares one slot, a fixed one-sixth ticket, market bands, capacity and T+1 exit. The study distinguishes known cash decisions from missing inputs and writes no APP effects.

The afternoon wake freezes the three study summaries plus their account evidence under `output/research/entry_clock_forward/reviews/`. Friday's weekly plan consumes the latest dated summary. At 20 mature opportunities compare both cost outcomes and attribution. At 40 freeze the first decision with its research manifests. An APP pilot requires a positive net result in both chronological halves and without the best day, positive absolute challenger profit, at least eight contrast days, corrected stress PASS and acceptable drawdown. The relay study also needs three separate positive low-board participation spells, at least 90% source coverage and reconciled funded entry/exit evidence. The cold-versus-cash sleeve has a 2% account drawdown budget; other challenges must not deepen their active reference's stress drawdown. Failed evidence triggers retention, retirement or a newly registered hypothesis. Weekly reviews assess low opportunity counts after 20 sessions even before a milestone.

From 2026-11-30 the existing entry-clock owner also observes Paper B opportunities while its A-performance factor is zero and compares APP strong-hold exits. The afternoon wake binds original Paper eligibility, price evidence and the pre-pause allocation to the separate funded account, then follows T+1 exits against cash. The APP study binds the natural closing decision, sellable quantity and quoted bid. The morning wake captures opening-session bids for both arms' outstanding quantities even when the APP lot is no longer held. The 11/27 爱朋医疗 decision is a dated historical case. Read pause_and_hold in the runner's output and each study's own receipts. Treat missing quotes, partial depth and missing scheduled observations as gaps or open quantities. Separate price models, estimated fees and actual APP fills. The afternoon wake also settles the four outstanding 11/20 and 11/26 model balances from their registered cost basis, reusing the same dated close quotes as the natural study. Historical balances do not count toward the recovery sample.

The entry-clock participants validate each model close against the instrument's dated price band. At the lower limit an exit also needs a matching 15:00 bid and visible depth. Positive remaining shares continue into the next session. Weekly attribution keeps incomplete price paths or missed windows visible when interpreting profits, drawdowns and matched ties.
