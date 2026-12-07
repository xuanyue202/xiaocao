#!/usr/bin/env bash
# Daily xiaocao paper-trade + data-accumulation automation (the compounding flywheel).
#   auto_daily.sh morning-prerecommend # ~09:10 prewake / 09:25:01 business: recommend + freeze review queue, then exit for prompt delivery
#   auto_daily.sh morning-execute      # 09:10 readiness / 09:25:01 frozen artifacts + bounded review + paper-record
#   auto_daily.sh morning              # manual compatibility: run both stages in one shell
#   auto_daily.sh eod        # 15:03 prewake / 15:10 business (after close): tick capture + forward A/B/F + monitor + settle + digest->WeCom + pipeline health
#   auto_daily.sh optimize   # ~weekly (trading Fri): capability flywheel — judge short-line + trend pipelines and record to the ledger
#   auto_daily.sh weekly     # Friday evening: deep flywheel review plan (Codex applies/finalizes evidence-backed changes)
# Capital flywheel: morning entries -> intraday staged exits -> eod settle/digest.
# Capability flywheel: eod accumulates training_rows + Book-T evidence -> optimize judges & records to kronos_screen/HYPOTHESES.jsonl.
# Trading-day guarded (skips weekends/holidays), logs to output/live/auto/.
set -uo pipefail
ROOT="${XIAOCAO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
PY="$ROOT/.venv/bin/python"
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
# Read and supervise a stable copy before the business workflow begins. A source
# edit can no longer change the bytes bash parses later in this run.
if [ "${XIAOCAO_DAILY_SNAPSHOT:-}" != "${BASH_SOURCE[0]}" ]; then
  exec "$PY" -m xiaocao.live.runtime_evidence launch --script "${BASH_SOURCE[0]}" --root "$ROOT" -- "$@"
fi
# Keep a dedicated operator stream outside command substitution and log redirects.
exec 3>&1
export XIAOCAO_DAILY_EVENT_FD=3
cd "$ROOT" || exit 1
export PYTHONPATH="$XIAOCAO_DAILY_HELPER:$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
run_python() {
  "$PY" -m xiaocao.live.runtime_evidence command -- "$@"
}
STEP="${1:-}"
case "$STEP" in
  morning-prerecommend) EXPECTED_AUTOMATION_ID="xiaocao-daily-morning" ;;
  morning-execute) EXPECTED_AUTOMATION_ID="xiaocao-daily-morning-execution" ;;
  *) EXPECTED_AUTOMATION_ID="" ;;
esac
if [ -n "$EXPECTED_AUTOMATION_ID" ] && { [ "${CODEX_AUTOMATION_ID:-}" != "$EXPECTED_AUTOMATION_ID" ] || [ -z "${CODEX_THREAD_ID:-}" ]; }; then
  echo "MORNING_TASK_IDENTITY_MISMATCH: expected=$EXPECTED_AUTOMATION_ID actual=${CODEX_AUTOMATION_ID:-missing} thread=${CODEX_THREAD_ID:-missing}" >&2
  exit 2
fi
if [ "${XIAOCAO_BOOK_T_V2_RUN_MODE:-real}" = "rehearsal" ] && [ -n "${XIAOCAO_BOOK_T_V2_REHEARSAL_DATE:-}" ]; then
  TODAY="$XIAOCAO_BOOK_T_V2_REHEARSAL_DATE"
else
  TODAY="$(date +%F)"
fi
LOG_DIR="$ROOT/output/live/auto"; mkdir -p "$LOG_DIR"
LOG="${XIAOCAO_DAILY_LOG:-$LOG_DIR/${TODAY}_${STEP}.log}"
log() { export XIAOCAO_DAILY_STAGE="$*"; echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }
run_book_b_morning() {
  local FREEZE_STATUS FREEZE_EXIT REVIEW_RENDEZVOUS FREEZE_RECEIPT
  FREEZE_RECEIPT="output/live/morning_consumers/paper-${TODAY}.json"
  log "check accepted shared KOL conditional preparation (cache-only; no current worker)"
  run_python scripts/kol_current_review.py paper-prepare --root "$ROOT" || true
  log "morning execute: wait for dated frozen recommendation + review queue (never rerun live_recommend)"
  FREEZE_STATUS="$(run_python scripts/wait_for_morning_freeze.py --date "$TODAY" --snapshot-path "output/live/book_b_live_freeze_${TODAY}.jsonl" --receipt-path "$FREEZE_RECEIPT" --timeout-sec "${XIAOCAO_MORNING_FREEZE_TIMEOUT_SEC:--1}" --poll-sec 2 2>&1)"
  FREEZE_EXIT=$?
  log "morning freeze result: $FREEZE_STATUS"
  if [ "$FREEZE_EXIT" -ne 0 ]; then
    log "Book B FAILED: dated frozen evidence unavailable; independent Book T will still run"
    return "$FREEZE_EXIT"
  fi
  log "bounded agent-review rendezvous (structured review only; timeout falls back to base picks)"
  REVIEW_RENDEZVOUS="$(run_python scripts/wait_for_agent_reviews.py --kol-preparation --intelligence-trade shadow --date "$TODAY" --morning-freeze-receipt "$FREEZE_RECEIPT" --timeout-sec "${XIAOCAO_AGENT_REVIEW_TIMEOUT_SEC:-180}" 2>&1)" || true
  log "agent-review rendezvous result: $REVIEW_RENDEZVOUS"
  log "paper-record ★E mode-qualified picks"
  if ! run_python kronos_screen/scripts/paper_record.py --date "$TODAY" --pick mode_exec_star --kol-review-receipt "$XIAOCAO_DAILY_RUN_DIR/paper-kol-review.receipt.json" --morning-freeze-receipt "$FREEZE_RECEIPT" --initial-capital 100000 --fee-rate 0.0001 --deploy-ratio 0.5 --max-total-exposure-ratio 1.0 --quality-governor shadow --intelligence-trade shadow >>"$LOG" 2>&1; then
    log "morning execute FAILED: Book B paper-record failed"
    return 1
  fi
}
run_book_t_shadow_if_frozen() {
  local input="output/live/book_t_v2_shadow_input_${TODAY}.json"
  local producer_args=(--prepare --judgment-wait-seconds 120 --date "$TODAY" --root "$ROOT" --run-mode "${XIAOCAO_BOOK_T_V2_RUN_MODE:-real}")
  if [ -n "${XIAOCAO_BOOK_T_V2_CAPSULE:-}" ]; then
    producer_args+=(--capsule "$XIAOCAO_BOOK_T_V2_CAPSULE")
  fi
  log "Book T v2 shadow: production producer (research namespace only)"
  if ! run_python scripts/book_t_v2_daily.py "${producer_args[@]}" >>"$LOG" 2>&1; then
    log "Book T v2 shadow DEGRADED: dated producer input was not created; this is a producer/readback failure, not sample-floor evidence"
    return 0
  fi
  if [ ! -f "$input" ]; then
    log "Book T v2 shadow DEGRADED: producer returned without a dated frozen input"
    return 0
  fi
  log "Book T v2 shadow: consume ${input} (research namespace only)"
  if ! run_python scripts/book_t_shadow.py \
    --input "$input" \
    --output-dir "output/research/book_t_v2_shadow" \
    --run-id "${TODAY}-book-t-v2-shadow" >>"$LOG" 2>&1; then
    log "Book T v2 shadow DEGRADED: frozen research input was not consumed; keep successful v1 control result"
    return 0
  fi
}
run_book_t_morning() {
  log "paper-record Book T trend basket (paper-only, independent account)"
  if ! run_python kronos_screen/scripts/paper_record.py --date "$TODAY" --initial-capital 100000 --fee-rate 0.0001 --trend-only >>"$LOG" 2>&1; then
    log "morning execute FAILED: Book T paper-record failed"
    return 1
  fi
  log "Book T control completed; original immutable receipt ready, shadow pending"
}
run_morning_books() {
  # Only preparation/waits overlap; paper_record owns the shared ledger lock.
  # Wait for BOTH children on every outcome; never orphan a ledger writer.
  local book_t_pid book_b_exit book_t_exit
  run_book_t_morning &
  book_t_pid=$!
  trap 'kill -TERM "$book_t_pid" 2>/dev/null || true; wait "$book_t_pid"; exit 143' TERM INT
  run_book_b_morning
  book_b_exit=$?
  wait "$book_t_pid"
  book_t_exit=$?
  trap - TERM INT
  log "morning business completed: Book B exit=$book_b_exit; Book T control exit=$book_t_exit; research pending"
  log "isolated APP-rule Book B research after both original business branches"
  run_python scripts/research_book_b_forward.py --phase morning >>"$LOG" 2>&1 || log "APP B research degraded; production receipts remain authoritative"
  if [ "$book_t_exit" -eq 0 ]; then run_book_t_shadow_if_frozen; fi
  if [ "$book_t_exit" -ne 0 ]; then return "$book_t_exit"; fi
  if [ "$book_b_exit" -ne 0 ]; then
    log "morning execution FAILED: Book B failed; Book T completed independently"
    return "$book_b_exit"
  fi
}
run_book_t_v2_daily_mark_if_frozen() {
  local input="output/live/book_t_v2_shadow_input_${TODAY}.json"
  if [ ! -f "$input" ]; then
    log "Book T v2 evidence: no morning input — daily mark not attempted (producer failure remains visible)"
    return 0
  fi
  log "Book T v2 evidence: append daily_mark to immutable decision"
  if ! run_python scripts/book_t_v2_daily.py --daily-mark --date "$TODAY" --root "$ROOT" >>"$LOG" 2>&1; then
    log "Book T v2 evidence DEGRADED: daily mark was not appended; formal paper ledger remains authoritative"
    return 0
  fi
}
# --- trading-day guard: `calendar latest` returns the latest trading day <= today ---
# weekly is an audit/review loop, not a trading action; it still runs on holiday Fridays.
if [ "$STEP" != "weekly" ]; then
  CALENDAR_STATUS=1
  CALENDAR_OUTPUT=""
  CALENDAR_MAX_RETRIES=3
  for attempt in $(seq 1 "$CALENDAR_MAX_RETRIES"); do
    CALENDAR_OUTPUT="$(run_python -m xiaocao calendar latest --date today 2>&1)"
    CALENDAR_STATUS=$?
    if [ $CALENDAR_STATUS -eq 0 ]; then
      break
    fi
    log "交易日历查询失败 (attempt ${attempt}/${CALENDAR_MAX_RETRIES})"
    printf '%s\n' "$CALENDAR_OUTPUT" | tee -a "$LOG"
    if [ "$attempt" -lt "$CALENDAR_MAX_RETRIES" ]; then
      sleep 2
    fi
  done
  if [ $CALENDAR_STATUS -ne 0 ]; then
    log "交易日历查询最终失败 — skip $STEP"
    exit $CALENDAR_STATUS
  fi
  LATEST="$(printf '%s\n' "$CALENDAR_OUTPUT" | tail -1 | tr -d '[:space:]')"
  if [ -z "$LATEST" ]; then
    log "交易日历查询为空 — skip $STEP"
    exit 1
  fi
  if [ "$LATEST" != "$TODAY" ]; then
    log "非交易日 (today=$TODAY, latest_trading=$LATEST) — skip $STEP"; exit 0
  fi
fi

case "$STEP" in
  morning-prerecommend)
    log "morning prerecommend: live_recommend (self-waits to 9:25)"
    if ! run_python scripts/live_recommend.py --no-stdout >>"$LOG" 2>&1; then
      log "morning prerecommend FAILED: live_recommend did not produce a usable recommendation"
      exit 1
    fi
    log "build AI intelligence review queue (zero-fetch; no score write)"
    if ! run_python scripts/build_intelligence_review_queue.py --date "$TODAY" --limit "${XIAOCAO_AGENT_REVIEW_QUEUE_LIMIT:-8}" >>"$LOG" 2>&1; then
      log "morning prerecommend FAILED: dated review queue was not frozen"
      exit 1
    fi
    PRERECOMMEND_FREEZE="$(run_python scripts/wait_for_morning_freeze.py --date "$TODAY" --snapshot-path "output/live/book_b_live_freeze_${TODAY}.jsonl" --timeout-sec 0 2>&1)"
    PRERECOMMEND_FREEZE_EXIT=$?
    log "morning prerecommend freeze result: $PRERECOMMEND_FREEZE"
    if [ "$PRERECOMMEND_FREEZE_EXIT" -ne 0 ]; then
      log "morning prerecommend FAILED: report and review queue did not form a valid dated freeze"
      exit "$PRERECOMMEND_FREEZE_EXIT"
    fi
    log "morning prerecommend ready -> output/live/recommend_${TODAY}.md"
    ;;
  morning-execute)
    run_morning_books
    BOOK_B_EXIT=$?
    log "surface 小草 posture prior (judgment lens only; NOT a filter on the deterministic picks)"
    run_python scripts/xiaocao_knowledge.py --posture >>"$LOG" 2>&1 || true
    log "record standing posture call (judgment-calibration loop; scored fwd at eod)"
    run_python scripts/posture_calibration.py --record-current >>"$LOG" 2>&1 || true
    if [ "$BOOK_B_EXIT" -ne 0 ]; then
      log "morning execution FAILED: Book B failed; Book T completed independently"
      exit "$BOOK_B_EXIT"
    fi
    log "morning execution done"
    ;;
  morning)
    log "morning: live_recommend (self-waits to 9:25)"
    run_python scripts/live_recommend.py --no-stdout >>"$LOG" 2>&1
    log "build AI intelligence review queue (zero-fetch; no score write)"
    run_python scripts/build_intelligence_review_queue.py --date "$TODAY" --limit "${XIAOCAO_AGENT_REVIEW_QUEUE_LIMIT:-8}" >>"$LOG" 2>&1 || true
    run_morning_books
    BOOK_B_EXIT=$?
    log "surface 小草 posture prior (judgment lens only; NOT a filter on the deterministic picks)"
    run_python scripts/xiaocao_knowledge.py --posture >>"$LOG" 2>&1 || true
    log "record standing posture call (judgment-calibration loop; scored fwd at eod)"
    run_python scripts/posture_calibration.py --record-current >>"$LOG" 2>&1 || true
    log "morning done -> output/live/recommend_${TODAY}.md"
    if [ "$BOOK_B_EXIT" -ne 0 ]; then exit "$BOOK_B_EXIT"; fi
    ;;
  eod)
    log "eod: tick-flow capture"
    run_python kronos_screen/scripts/eod_capture.py >>"$LOG" 2>&1
    # date_kline (daily OHLCV) feed lags weeks; reconstruct today's daily bar from
    # minute (current) for held + signalled codes so the learning substrate stays
    # current. Rate-limited (API throttles on bursts). Non-fatal.
    log "refresh daily bars from minute (bypass lagging date_kline feed)"
    run_python scripts/refresh_daily_cache.py >>"$LOG" 2>&1 || true
    run_book_t_v2_daily_mark_if_frozen
    # data health GATES the capability (learning) half: a critical finding (e.g.
    # duplicate snapshots) must NOT be fed into training_rows/the ledger, or the
    # flywheel learns from a 真的谎言. The capital half (monitor/settle/digest)
    # still runs for visibility.
    log "data health check (catch dirty data before trusting A/B)"
    if run_python scripts/data_doctor.py >>"$LOG" 2>&1; then DATA_OK=1; else DATA_OK=0; fi
    # governance pre-flight: fail-closed if the learning substrate is zero-padded /
    # stale (data_guard / DATA_QUALITY.md). Complements data_doctor.
    if [ "$DATA_OK" = "1" ]; then
      if run_python scripts/learning_preflight.py >>"$LOG" 2>&1; then :; else
        DATA_OK=0; log "learning_preflight FAILED (dirty substrate) — won't learn"; fi
    fi
    if [ "$DATA_OK" = "1" ]; then
      log "forward_eval (A/B/F + executable mode evidence)"
      run_python kronos_screen/scripts/forward_eval.py --live-only --fee-rate 0.0001 >>"$LOG" 2>&1
      log "intelligence shadow eval (cached one-line sentiment vs realized training rows)"
      run_python scripts/research_intelligence_shadow.py --end "$TODAY" >>"$LOG" 2>&1 || true
    else
      log "data health CRITICAL — SKIPPING forward_eval + capability record (won't learn from dirty data)"
    fi
    log "monitor open paper positions"
    run_python scripts/live_monitor.py --execute-sells >>"$LOG" 2>&1 || true
    log "monitor open Book T trend positions"
    run_python scripts/live_monitor.py --book T --execute-sells >>"$LOG" 2>&1 || true
    log "settle book A (validated next-close reference)"
    run_python kronos_screen/scripts/settle_book_a.py >>"$LOG" 2>&1 || true
    log "settle book T (wide trend stop / low-turnover rebalance)"
    run_python kronos_screen/scripts/settle_book_t.py >>"$LOG" 2>&1 || true
    log "pnl decomposition (pick_alpha / entry_slippage / exit_timing)"
    run_python kronos_screen/scripts/decompose_pnl.py >>"$LOG" 2>&1 || true
    PAPER_VS_MARKET_START="${PAPER_VS_MARKET_START:-2026-06-01}"
    PAPER_VS_MARKET_OUT="output/research/paper_vs_market_${PAPER_VS_MARKET_START}_${TODAY}.md"
    log "paper vs market benchmark -> ${PAPER_VS_MARKET_OUT}"
    run_python scripts/research_paper_vs_market.py \
      --start "$PAPER_VS_MARKET_START" \
      --end "$TODAY" \
      --output "$PAPER_VS_MARKET_OUT" >>"$LOG" 2>&1 || true
    log "final status digest deferred to eod_closeout after APP, statement and daily review"
    # Capability flywheel: health-check daily, RECORD a dated verdict weekly (Fri)
    # so the loop turns automatically without a separate scheduler — but only on
    # clean data. On-demand recording is still `auto_daily.sh optimize`.
    if [ "$DATA_OK" != "1" ]; then
      log "capability flywheel SKIPPED (data health critical)"
    elif [ "$(date +%u)" = "5" ]; then
      log "capability flywheel (weekly Fri): judge + record verdict -> ledger"
      run_python scripts/continuous_optimize.py --record >>"$LOG" 2>&1 || true
      log "trend capability flywheel (weekly Fri): judge + record Book T verdict -> ledger"
      run_python scripts/trend_optimize.py --record >>"$LOG" 2>&1 || true
    else
      log "pipeline health check (capability flywheel, no record)"
      run_python scripts/continuous_optimize.py >>"$LOG" 2>&1 || true
      log "trend pipeline health check (trend_guards, no record)"
      run_python scripts/trend_optimize.py >>"$LOG" 2>&1 || true
    fi
    # Three-flywheel health on the dashboard every eod. ① capital + ② capability
    # auto-turn; ③ strategy is a human gate. --notify-blocked escalates to WeCom
    # ONLY if a PASS verdict is pending with no actuator (a validated edge with
    # nowhere to go) — a real anomaly the human must act on, never auto-applied.
    log "flywheel self-check (3 飞轮健康度；③ 策略 actuator 状态)"
    run_python scripts/flywheel_selfcheck.py --notify-blocked >>"$LOG" 2>&1 || true
    log "小草 posture freshness check (flag if the distilled prior has gone stale)"
    run_python scripts/xiaocao_knowledge.py --check >>"$LOG" 2>&1 || log "⚠ 小草 posture STALE — 重蒸馏最新转录并更新 reference/experience/posture_current.json"
    log "judgment calibration: score posture calls whose fwd window closed, then distill (defensive hit-rate = distill signal)"
    run_python scripts/posture_calibration.py --score >>"$LOG" 2>&1 || true
    run_python scripts/posture_calibration.py --distill >>"$LOG" 2>&1 || true
    log "exit calibration: record today's exit decisions, score closed windows, then distill (per-rule hit-rate = distill signal)"
    run_python scripts/exit_calibration.py --ingest --score --distill >>"$LOG" 2>&1 || true
    log "flywheel sweep: reconcile verdict ledger (retire REJECTED, tag PASS) + log the test-priority queue (backlog consumer; authority=0)"
    run_python scripts/flywheel_sweep.py --top 8 >>"$LOG" 2>&1 || true
    log "eod done"
    ;;
  optimize)
    log "capability flywheel: judge live short-line pipeline under discipline guards + record to ledger"
    run_python scripts/continuous_optimize.py --record >>"$LOG" 2>&1 || true
    log "trend capability flywheel: judge Book T under trend_guards + record to ledger"
    run_python scripts/trend_optimize.py --record >>"$LOG" 2>&1 || true
    log "optimize done -> kronos_screen/HYPOTHESES.jsonl"
    ;;
  sweep)
    # weekly backlog consumer: deeper ranked queue + ledger reconciliation. Report-only,
    # never promotes (authority=0). Surfaces the oldest/highest-recurrence priors to research.
    log "flywheel sweep (backlog consumer): reconcile ledger + rank ALL untested candidates by test-priority"
    run_python scripts/flywheel_sweep.py --top 30 >>"$LOG" 2>&1 || true
    log "sweep done (report-only; pick a top cache-expressible candidate -> research_run.py -> §10 gate)"
    ;;
  weekly)
    log "weekly deep review: record short-line + trend verdicts before planning"
    run_python scripts/continuous_optimize.py --record >>"$LOG" 2>&1 || true
    run_python scripts/trend_optimize.py --record >>"$LOG" 2>&1 || true
    log "weekly deep review: reconcile/rank backlog"
    run_python scripts/flywheel_sweep.py --top 30 >>"$LOG" 2>&1 || true
    log "weekly deep review: refresh distill action log"
    run_python scripts/distill_transcript.py --refresh-action-log >>"$LOG" 2>&1 || true
    run_python scripts/research_book_b_forward.py --phase report >>"$LOG" 2>&1 || log "APP B funded evidence report degraded"
    log "weekly deep review: refresh cache-only shortline comparison"
    if ! run_python scripts/research_shortline_comparison.py --end "$TODAY" >>"$LOG" 2>&1; then
      log "weekly supporting_health=degraded: shortline comparison unavailable; no return improvement inferred"
    fi
    log "weekly deep review: build fixed-input plan"
    run_python scripts/weekly_deep_review.py --plan --date "$TODAY" >>"$LOG" 2>&1 || {
      WEEKLY_PLAN_EXIT=$?
      log "weekly plan FAILED: fixed-input plan unavailable; inspect original command evidence"
      exit "$WEEKLY_PLAN_EXIT"
    }
    log "weekly plan ready -> output/live/weekly_plan_${TODAY}.json; Codex should apply evidence-backed changes, validate, then finalize/commit"
    ;;
  *)
    echo "usage: auto_daily.sh {morning-prerecommend|morning-execute|morning|eod|optimize|sweep|weekly}"; exit 2;;
esac
