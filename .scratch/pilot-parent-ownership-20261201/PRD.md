# Preserve proved parent ownership for the authorized 09:46 child

Status: in_progress

Observed 2026-12-01: original plan 2100 shares was sealed as 2000 early plus
100 at 09:46. The original 2000-share order 6000048 filled. The distinct child
was skipped without a submit claim because the native capability reported
2000 as both manual and owned shares and the BUY ownership guard refused it.
Source: output/live/opening_acceptance_2026-12-01/pilot_conflict_readback.json
and the immutable assignment/disposition under the execution state directory.

Only an original-owner active child whose hash is bound by entry_clock_pilot
may classify its verified parent's filled quantity as owned rather than manual.
Subtract only that quantity from the current account-bound native position.
Any residual shares still block as manual; a current position below the proved
parent fill must fail closed. Ordinary BUYs and SELLs retain existing behavior.
Both fresh and batch-reused native probes must enforce the same boundary.

Preserve all capital, quote, risk, account, lot, clock, order-id and exact-once
checks. Preserve today's original skipped child, all service/ownership/account
records and the original EOD run. Do not replay a trade or manufacture a sample.

Validation: offline native adapter and actual ownership guard, including exact
parent-only holding, extra manual shares, missing/stale authorization, and an
inconsistent current position. Test only after the legal APP engineering gate.
Package the runtime and independently review Standards and Spec against baseline
9ae4db0e001e7e2b296fd8421e1ec209d610a472, using an explicit repair-file allowlist.
Future natural acceptance is the next eligible original-owner child; existing
assignment/holding/pause rules may prevent immediate allocation.
