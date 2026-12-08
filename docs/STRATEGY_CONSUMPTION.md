# Strategy consumption map

This is a consumer index, not a second parameter source or profitability verdict.
Business authority is OPERATING_CONTRACT; values are source/params/protocols;
receipts prove actual use. WHY: similarly named legacy, formal and research fields
must not be flattened into one trading policy during context compression.

The [2026-12-08 Book B position review](reviews/2026-12-08-book-b-position-model.md)
maps batch targets, account/KOL caps and carried exposure. New-BUY scaling is
not a target total holding ratio or an automatic portfolio rebalance.

## Strategy modules and actual consumers

| Module in src/xiaocao/strategy | Role / consumption | Authority boundary |
|---|---|---|
| __init__ | exports runner/v2 types | Export does not mean deployed formal writer |
| rules | raw lianban/dixi/direction/qibao candidates; runner/research | Candidate generation precedes formal qualification/risk/fill |
| runner | CLI/recommendation/backtest orchestration, structural enrichment | Legacy profile/regime opt-ins do not replace formal E |
| adaptive | optional legacy active/shadow history | Adaptive active is not formal mode_switch ACTIVE; fitness remains shadow |
| mode_switch | formal mode evidence, selection and board-lot sizing for APP/Paper | Current qualifications/slots/weights/lots; §2a v2 COLD exception and bounded v3 preference selection |
| params | declarative registry, rules/exit imports and kronos literal drift tests | Search range is not tuning authority; evidence weighting is not deployment weighting |
| state | dated cached state features | Feature vector is not current account or independent strategy authority |
| regime | research/telemetry mode fitness | Failed regime deployment proposals do not create a new market timing veto |
| explain | signal/feature explanation | Narrative cannot requalify a candidate |
| bigcap | share-count cohort proxy used by research/trend | Proxy is not current market-cap proof |
| mainline | repeated block top-K persistence | Structural opt-in enrichment, not a global execution gate |
| mainline_signal | cache trend-strength/rotation research | Historical concept returns have a source/date limitation; research prose is not formal T selection |
| intraday_entry | minute-axis research filters | A9:30–9:35 feature cannot act as an available9:25 input |
| trend_rules | formal T v1 candidate/alignment/switch rules | Independent sleeve, T+1 and paired switches, not B short-line ranking |
| kol_reference | published MaChe reference/shadow annotation for T v1 | Authority0 cannot change eligibility/order/fill/sizing/exits |
| trend_snapshot | v2 evidence-bound semantic snapshot | No instrument/account/fill authority; source/currentness clocks retained |
| theme_instrument_resolver | v2 snapshot/catalog→universe | Reviewed aliases/contracts/provenance, no guessed ticker or writer |
| book_t_selector | v2 theme/expression deterministic plan | Plan not fill; cannot replace v1 formal control before gates |
| book_t_budget | T original capital/control-transition/shadow bounds | Already allocated30% sleeve, no second haircut or post-control fill reuse |

Static baseline audit mapped19 modules and70 strategy-related import sites; some
research callers were inventoried by imports, not fully validated for returns,
look-ahead or correctness. The detailed review records that limit explicitly.

## Consumer result boundaries

| Consumer | Inputs/decision | Result requiring its own proof |
|---|---|---|
| Original producer | current source directory/detail/price and formal mode evidence | One immutable original bundle; not a trade |
| APP morning | original bundle→adjudication→primary permission filter/reseat→current risk/allocation | final_plan, unique service orders/fills, owned ledger and accounting separately |
| Paper B /A reference | original bundle, own allocation, verified first-minute HIGH stress cost | Model fills/skips/cash; A/B paired entry, not APP execution |
| T v1 | trend rules and original independent sleeve | Original control receipt/raw account/positions/trades |
| T v2 | published snapshot→instrument universe→selection plan→shadow | Isolated research only until consumption/human gates;5/20 natural gates distinct |
| Funded B control/challenges | registered app-b-forward-funded-v1, independent accounts/future windows | Model path/fees/marks/coverage, never APP fills or alpha proof |
| APP DAY limit research | Original affordable APP BUY intent seen before 09:31, identical 100-share / 3,000-yuan research arms at 09:31 and 09:46, resting until close, guarded T+1 exits and weekly paired NAV | [Daily research owner](../scripts/research_day_limit_pair.py), research only. The original APP order is observed separately. |
| Entry-clock research | Original Book B freeze, 09:31/09:45/09:46 minute points, next tradable close → independent funded shadow accounts | [Prospective reader](../scripts/research_entry_clock.py), authority 0. Weekly review uses natural coverage, net NAV and drawdown for cold vs cash and selected 09:46 vs 09:31. |
| Paper B pause | Original Paper selection, fill eligibility, first-minute HIGH and size before the A performance pause; retain drawdown, KOL and cash limits | [Pause-period observer](../scripts/research_pause_opportunities.py). Isolated buy and cash accounts share the original funding. Its observations support a human recovery review. The [historical carry ledger](../scripts/research_pause_carry.py) settles the remaining 11/20 and 11/26 quantities separately. |
| APP strong hold at close | Actual closing decision, owned sellable shares and time-stamped bid; compare a modeled sale at that bid against later quotes for the same shares | [Hold/exit observer](../scripts/research_app_hold_exit.py). Keep near-limit and large daily gains separate, with remaining quantity, capacity, costs and paired net difference. |
| KOL source analyst | complete source→thesis/coverage→reader/longitudinal semantics | Draft/parent acceptance and publication separate; profile config owns model |
| KOL current-applicability | every eligible published view plus current request/account/freeze | Reviewed exact policy publication and actual adoption; not source reauthoring |
| EOD /Weekly | actual raw effects/coverage, journal, immutable feedback/research | Accounting finality, next-window readiness and strategy promotion separate |

## Important WHY at the seam

- Ordinary COLD remains a gate. Only explicit cited/reviewed Xiaocao v2 named-mode
  follow can restore COLD within original frozen candidates; UNKNOWN mode and all
  account/capital/market/claim constraints remain. General focus is not an order.
- `kol/selection.py` is the shared pure mode/sector/candidate sorter used by
  producer preparation preview, reviewed exact-batch v3 APP/Paper derivation
  and offline replay. It changes eligible seats/ranks, not raw strategy scores,
  frozen bytes or account allocation. Producer preview remains authority0.
- Primary APP excludes688/689 before selecting seats, then scans qualified original
  ranks so account permission does not waste a legitimate slot. This does not
  change Paper/funded rules or prove yesterday's rejected order.
- Paper first-minute HIGH is an intentionally adverse cost benchmark. A later day
  HIGH, point maximum or VWAP cannot certify the minute; lowering cost changes
  the experiment. Missing proof is source failure, not ordinary no-buy.
- Source reuse clock, quote clock, viewpoint validity, policy expiry and native
  evidence age are different contracts. A single generic freshness TTL is unsafe.
- Funding is not profit; pending cash is not an economic loss. Qualified current
  cash/owned marks/risk may coexist with unknown final fees/PnL. No invented NAV,
  automatic cash classification, reset high-water/pause or manual-lot absorption.
- Old service uncertainty stays on its original claim. It does not by itself prove
  today's whole account unusable; §1e requires real current affected scope.
  The bounded inherited-BUY isolation path is implemented; the original
  2026-11-02 morning independently bought 300561 while retaining the old UNKNOWN.
  Each new batch still needs fresh cash, potential-reserve/exposure and risk
  proof. This acceptance does not prove old-order finality or complete accounting;
  see [the weekly execution review](reviews/2026-11-06-weekly-execution-review.md).
- Soft exit deferral avoids sparse morning-low liquidation; hard/protective exits
  retain actual permissions. Use current closing launcher/exit_policy timing,
  not a historical14:55 sentence or new research feature.
- Pre~2024-05-13 concept-rank returns are zero-filled. Rank history is not return
  history; stock-level returns or proved later panels are required for that research.
- Valid no-trade is an observation; engineer-missed execution is missing data.
  Evaluate whole opportunity funnels and independently comparable trades, not
  report counts, daily-return rows or only successful runs.

## Change the correct owner

Read Contract completely before changing strategy semantics. A source/parameter
change needs affected behavior validation; permanent promotion uses the registered
research manifest/evidence/OOS/rollback gates and §10. An instruction refactor
preserves values/protocols and legacy evidence. See CONTEXT_ENGINEERING.md for
why placement, role/phase loading and closed-loop review. Runtime unresolved
orders/fees are not rewritten to make either documentation or research look green.

The original APP morning runner owns the bounded 09:46 split after the ordinary result (§4a). Its assignment binds the full approved order, reduced early leg, distinct child ID and co-funded 09:31 shadow. The existing 09:17/15:17 research owner seals the child comparison, tracks actual ownership and final fees across days, and independently observes the first available successor when the eligible 09:32 relay leader is sealed at 09:45. Weekly fixed-input evidence includes the individual split comparisons, risk stop and funded relay result against cash.

The [relay-cycle study](../src/xiaocao/research/relay_cycle.py) observes the index and the relative morning performance of yesterday's first-board and continuing multi-board members of the relay ranking. High leaders that broke their streak on the prior day form a distinct population. The [weekly funded comparisons](../scripts/research_forward_review.py) break after-cost differences into gains captured and losses avoided, with separate concentration, source coverage and conditional results. The [Paper reserve audit](../src/xiaocao/research/paper_reserve_coverage.py) follows frozen seat selection through opening cost capture and final allocation using original Paper evidence. Paper captures the union of every eligible current priority and its original top eight reserves. Weekly attribution follows a priority missing from the pre-risk allocation, even when it was quoted. It reports the incremental proceeds from increasing a selected position and from buying a reserve replacement separately.

The [broken-streak panel](../scripts/research_broken_high_panel.py) follows consecutive sessions from the original morning producer's candidate observations. The weekly research supplement reports losses of coverage when a previous leader is absent and separates pre-registration and prospective dates. It supplies price evidence for considering a future funded comparison.

The morning Book B producer freezes a parallel within-mode rank for 标杆短线起爆 next to the existing rank. Each candidate carries the eligible count across all modes and the number covered by each model. A partially covered model contributes a neutral percentile to this research ordering. The [weekly reader](../src/xiaocao/research/breakout_coverage.py) binds the observation to the original snapshot and publication time. Paper's consumer receipts establish the actionable seats and buys. The [weekly workpaper](../.codex/skills/xiaocao-trading/references/tasks/weekly.md) also compares holding the original purchase amount in cash when a bought mode's prior executable return was nonpositive, using the same costed account and original exits across modes.

From the December 4 review the [funded Paper comparison](../src/xiaocao/research/weekly_mode_cash.py) follows original buys against cash through exit and measures the opportunity cost of skipping weak-market entries. The [weekly insight decisions](../src/xiaocao/research/weekly_insights.py) follow each hypothesis across frozen plans into the existing change ledger. A qualified bounded APP referral goes to its named execution owner under its registered protocol and §10. The APP owner's authorization, deployment and subsequent fills supply the execution evidence.
