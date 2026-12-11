# 小草每周深度复盘 2026-12-11

## 先看结论

- 本周五项KOL判断接口已可表达，仍没有正式新政策或可归因收益；来源中的A股窄轮动、AI商业化与加密停手具有不同资产/条件，不能合成交易指令。
- APP暂计净值59833.44→59160.79，本周-672.65/-1.12%；四指数同日期等权-0.09%。61单实际费用与现金未核，最终PnL未知。Paper B十原交易日0BUY，T本周-75.98。
- 已将学习落入32项EOD回应、两个原洞见与三个稳定KOL实验槽；mode-cash继续观察，fill-asymmetry补资金证据。没有到期合格新APP转介，也无策略改动需用户批准。
- 09:46旧已证净差普通/压力-2632.26/-2879.90；12-07起资金流缺口使本周完整结果未知。三APP分配0child成交；旧12-04影子退出缺口触发周读取误报，只读修复经62项针对性回归和原冻结字节复核，净差仍未知；不改原plan或补历史退出。
- 独立补充各运行一次：T十自然日0止损/回买，双成本净差0；Paper十日0BUY无隔夜匹配；断板70名称日28可见/42失覆盖，不能选幸存样本报优势。
- 下一周度复核2026-12-18。重点是600839原3600股次窗保护、实际费用、持续容量与原研究缺证；详见[执行复核](../../docs/reviews/2026-12-11-weekly-execution-review.md)及[研究补充](../../docs/reviews/2026-12-11-weekly-research-supplement.md)。
- 本周保留研究提案，策略证据不足，未改变参数或交易权限。
- 自动改策略代码：没有。没有完整证据链时只产出提案/审计，不想当然改策略。
- 需要你确认的事项：0 个；另有 1 条本地工作区提醒，见下一节。

## 执行与输入审计

- APP 执行故障复核：未结计划 3，阻断检查点 5，缺失 EOD 0，缺失结算日 5，缺失日复盘 0；逐项核对卖价/买盘/成交窗口及后续买入影响，不能只归为外部状态。
  - 未结 `book-b:2026-09-18:000572.XSHE:SELL:087c4339d890`：unknown / NATIVE_HISTORY_QUERY_CAPTURE_INCOMPLETE；委托 6007019；证据 `output/live/book_b_live_execution/events.jsonl`（sha256=61853ac93aefde559dea8d8f5c6b99d4fc6909866bc735e7b67ff1a12553254f）
  - 未结 `book-b:2026-09-30:301382.XSHE:SELL:9c1cb5e059e5`：unknown / NATIVE_HISTORICAL_STATUS_UNPROVEN；委托 6004811；证据 `output/live/book_b_live_execution/events.jsonl`（sha256=61853ac93aefde559dea8d8f5c6b99d4fc6909866bc735e7b67ff1a12553254f）
  - 未结 `book-b:2026-10-29:688028.XSHG:BUY`：unknown / NATIVE_HISTORY_QUERY_CAPTURE_INCOMPLETE；委托 None；证据 `output/live/book_b_live_execution/events.jsonl`（sha256=61853ac93aefde559dea8d8f5c6b99d4fc6909866bc735e7b67ff1a12553254f）
  - 缺失结算：2026-12-07, 2026-12-08, 2026-12-09, 2026-12-10, 2026-12-11

## 每日发现与周度处理

- 冻结每日交接 33 份；待回应 32 项；证据缺口 0 项。
- `app-0946-split-parent-owned-misclassified`（2026-12-01–2026-12-11，9 次）：本日原09:46 child no_submit/ordinary_leg_unreconciled；原parent此前仍pending，09:46:54后才读回filled，未重放child。此原因不同于旧MANUAL_HOLDING_CONFLICT；91681d1f/137PASS保留，无新child提交采用样本。；状态 repaired。 周度 verify：累计三份原拆单分配、零子单成交。12-11原600839早单09:46前仍未核清，child no_submit正确；09:46:54后父单全成不能复活子单。12-01父仓修复与137PASS不是自然child成交验收。；负责人 original APP morning / xiaocao-daily-eod repair owner；下一步 下一自然合格分配核父仓识别、原腿终态/uncertainty与共资shadow；保留十份上限。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-actual-fees-and-unclassified-cash`（2026-10-26–2026-12-11，33 次）：APP策略cash=30792.79/markedNAV=59160.79/ownedMV=28368.00/净投入=65845.40；61单实际费用与现金reserve待核，最终PnL/正式settlement未知，SQLite平衡不替代财务最终性。；状态 open。 周度 needs_evidence：同资金head暂计NAV59833.44→59160.79，周变动-672.65/-1.1242%；61单实际费用和现金reserve待核，最终PnL/正式settlement仍N/A。；负责人 native fee/cash evidence owner; xiaocao-daily-eod reconciles；下一步 原费用/现金owner只按同账户逐委托原生费用/资金凭证补证；不平差、不重置本金/高点。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-current-buy-order-identity-unproven/2026-10-29/688028.XSHG`（2026-10-29–2026-12-11，31 次）：旧688028 BUY300仍UNKNOWN/原claim/同代码门；原盘后完整快照无该股，面向预计12-14 futurehold/相关未归属敞口0。300可能未成及28040.81历史承诺释放仅为上界，不是历史零成交、新现金或每日重复释放。；状态 open。 周度 needs_evidence：旧BUY300无精确终态，UNKNOWN/claim/同代码门保留；本周fresh origin-bound v2及完整持仓界定旧futurehold/unowned exposure0，独立600467/600839准入成交反证全局堵买。28040.81是历史上界，不是每日报出新释放资金。；负责人 original APP morning order evidence owner; next legal read-only reconciliation owner；下一步 原订单owner精确只读对账；新日期独立准入重新核保守经济边界。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-forward-funded-v1/app_b_control`（2026-10-26–2026-12-11，33 次）：authority0 modelNAV=89465.49/open=0，完整roundtrip=9；缺窗/资金/时点/权限不同不可比。；状态 insufficient_evidence。 周度 continue：原app_b_control独立资金NAV=89465.49，本周无新增资金收益证明；报告生成不延长覆盖，缺10-28morning/12-07研究窗等、权限/费用/clock与APP不同。；负责人 xiaocao-weekly-deep-review / existing funded research owner；下一步 原funded owner继续未来自然窗口、完整资金路径/费用/持仓/缺窗；不以daily行或A/B退出数充独立样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-forward-funded-v1/mode_m`（2026-10-26–2026-12-11，33 次）：authority0 modelNAV=96377.57/open=0，完整roundtrip=2；缺窗/资金/时点/权限不同不可比。；状态 insufficient_evidence。 周度 continue：原mode_m独立资金NAV=96377.57，本周无新增资金收益证明；报告生成不延长覆盖，缺10-28morning/12-07研究窗等、权限/费用/clock与APP不同。；负责人 xiaocao-weekly-deep-review / existing funded research owner；下一步 原funded owner继续未来自然窗口、完整资金路径/费用/持仓/缺窗；不以daily行或A/B退出数充独立样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-forward-funded-v1/no_kol`（2026-10-26–2026-12-11，33 次）：authority0 modelNAV=89465.49/open=0，完整roundtrip=9；缺窗/资金/时点/权限不同不可比。；状态 insufficient_evidence。 周度 continue：原no_kol独立资金NAV=89465.49，本周无新增资金收益证明；报告生成不延长覆盖，缺10-28morning/12-07研究窗等、权限/费用/clock与APP不同。；负责人 xiaocao-weekly-deep-review / existing funded research owner；下一步 原funded owner继续未来自然窗口、完整资金路径/费用/持仓/缺窗；不以daily行或A/B退出数充独立样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-forward-funded-v1/open_limit`（2026-10-26–2026-12-11，33 次）：authority0 modelNAV=90171.36/open=0，完整roundtrip=9；缺窗/资金/时点/权限不同不可比。；状态 insufficient_evidence。 周度 continue：原open_limit独立资金NAV=90171.36，本周无新增资金收益证明；报告生成不延长覆盖，缺10-28morning/12-07研究窗等、权限/费用/clock与APP不同。；负责人 xiaocao-weekly-deep-review / existing funded research owner；下一步 原funded owner继续未来自然窗口、完整资金路径/费用/持仓/缺窗；不以daily行或A/B退出数充独立样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-lifecycle-three-distinct-receipts`（2026-10-26–2026-12-11，33 次）：原ACTIVE四川长虹600839计划3600@8.04，一次claim/柜台6000060；09:27:46委托、原服务成交时间09:37:21，09:46:54对账full3600。晨间原终态unresolved保留。9保护槽中7次完整评估均T+1/sellable0，09:35原单pending与10:25APP不完整是2个原缺口；下午LIMIT_DOWN_NO_BID，14:45无SELL。原EOD无新单，currentowned3600。；状态 observed。 周度 continue：本周三BUY(含独立用户100股实验)/四SELL各有原同单全成。12-11服务09:37:21成交，09:46:54才回读，晨间unresolved原件保留。7/9保护完整，09:35待核和10:25incomplete不补覆盖；当前自有3600股。；负责人 xiaocao-daily-eod verifies; xiaocao-weekly-deep-review synthesizes；下一步 分别核委托/成交/owned/会计；下一原窗口重验600839，禁止用后读终态改旧回执。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `app-b-star-market-permission-filter`（2026-10-29–2026-12-11，31 次）：本日唯一冻结600839普通股ACTIVE，0STAR排除；独立BUY实际准入/成交证明旧688028经济隔离没有全局停买，同代码栅栏不变。普通股成交不是新的STAR权限验证。；状态 verified。 周度 continue：本周普通股独立准入不证明新增STAR权限；11-02既有科创过滤/顺位补位自然证明保持，旧688028不因此判拒绝。；负责人 original morning repair owner / next natural owner；下一步 维持原权限过滤、排序/每模式一席、预算与COLD/UNKNOWN门，按真实触发复验。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `automation-turn-without-first-business-command`（2026-10-29–2026-12-11，31 次）：今日12原业务Thread/9保护回执与9Paper journal在；本EOD线程15:05:58创建，唯一shell15:08:20启动、15:10代码gate，15:03名义预唤醒未由当前trace证明；上游延迟原因unknown，不能称纯scheduler延迟。12-07五槽无first-business旧缺口不回填。；状态 open。 周度 needs_evidence：12-07五槽pending约0.8–1.5秒auto archive而无actualThread/first-business；后四日正常槽不能补样本。ACTIVE/RRULE和无WARN不能证明当时运行；磁盘极低只是竞争解释，平台根因未证。；负责人 Codex runtime evidence owner; Weekly evidence review；下一步 Codex runtime证据owner按精确pending/平台trace补首失败机制，保留缺窗；不补跑或无依据改schedule。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `book-t-control-snapshot-consumer-race`（2026-11-10–2026-12-11，24 次）：本日producer0但consumer1明确ENOSPC，不能声称T消费成功或把问题归为已修竞态复发。producer的formal mutation0、及时snapshot admission与消费者完整留档各自验收。；状态 verified。 周度 continue：已修快照竞态与本周ENOSPC不同。12-07/12-11原producer0、consumer1在frozen temporary写失败；及时received_snapshot_only/正式账0变更不证明consumer完成。；负责人 xiaocao-daily-eod repair owner / next original Paper morning-execute；下一步 原T owner下一原请求前核输出容量，分别验producer/consumer原件；不回放旧失败或改控制账。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `book-t-v2-contiguous-day-gap`（2026-10-29–2026-12-11，31 次）：原T请求2026-12-11T01:32:08.776512+00:00/deadline=2026-12-11T01:34:08.776512+00:00，accepted=2026-12-11T01:33:29.325964+00:00/received_snapshot_only；producer0/consumer1(ENOSPC写frozen临时文件)，0theme/0actions/producer正式ledger mutation0。原消费者未完成checkpoint、旧缺日不补跑。；状态 observed。 周度 deepen：本周及时snapshot admission仍0有效主题；12-07/12-11消费者缺checkpoint，非连续真实日与5/20工程、60/50策略门分别保留。；负责人 original Book T evidence owner / Weekly；下一步 原T/source owner提供完整受界语义与真实自然连续性；历史缺日不补样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `book-t-v2-judgment-deadline-missed`（2026-11-18–2026-12-11，18 次）：本日accepted=2026-12-11T01:33:29.325964+00:00早于deadline=2026-12-11T01:34:08.776512+00:00，为received_snapshot_only/0有效theme；消费者后续ENOSPC独立记录。11-18/25/26超时与连续性缺口保留，及时snapshot不是语义决策/完整消费。；状态 open。 周度 verify：12-11原01:32:08.776Z请求/01:34:08.776Z截止，01:33:29.326Z接受；及时只反证接口恒不可达，received_snapshot_only没有完整主题判断，旧11-18/25/26超时不关闭。；负责人 original next Paper morning supervisor; xiaocao-daily-eod evidence owner; Weekly causal review；下一步 控制等待期预定位原接口和完整输入，原120秒内review/accept；完整语义、准时和消费分别验收。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `eod-feedback-paper-source-terminal-binding`（2026-11-02–2026-12-11，30 次）：原Paper 43steps/22stdout hashes核验/source={'status': 'unchanged', 'changed_sources': []}；APP及3post owner/date/argv/stdout/diagnostics/真实终态顺序逐项核对。；状态 verified。 周度 continue：冻结33份daily、32稳定义务，最新Paper43steps/22stdout hash及APP/三个post原终态身份时序已核；新原件不重建旧缺日。；负责人 xiaocao-daily-eod；下一步 下原EOD继续绑定两个业务及3post真实终态、同observation和本周32回应。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `eod-final-digest-before-app-terminal`（2026-10-26–2026-12-11，33 次）：唯一Paper→APP→statement/research/feedback→原快照DAY双查→review→一次closeout。APP/statement/digest同一原observation；业务/内容/送达/humanACK分别验收。；状态 verified。 周度 continue：本周APP→statement→digest同observation，review晚于原两业务/3post；delivery不等于humanACK。12-04的31回复本周被实际EOD读回，本次32回复仍待下一原EOD采用。；负责人 xiaocao-daily-eod；下一步 下一EOD核本周ledger/manifest实际读回及完整终态后封存，不因改文案重发。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `eod-learning-backlog-needs-weekly-prioritization`（2026-10-26–2026-12-11，33 次）：本日APP600839从8.04到7.88毛浮亏576(约-1.99%)，不能仅称正常波动。原ACTIVE/原单价时点与原服务09:37成交、7次T+1保护和10:25漏观察分别纳入Weekly等资金含成本反事实。Paper无BUY由独立killfactor0，不可推KOLalpha。；状态 observed。 周度 deepen：本周主要延续损失是12-04红宝丽2000股入7.13/12-07出6.14毛亏1980，较上周标记再亏1140；正模式收益未阻止隔夜风险，T+1和正确止损不证明策略优势。09:46研究首未证资金流12-07。；负责人 xiaocao-weekly-deep-review；下一步 继续原mode-cash及fill-asymmetry两洞见，以等资金费用/完整缺窗和卖出约束证伪；不增加KOL槽或自动调门。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `eod-research-no-action-terminal`（2026-10-27–2026-12-11，32 次）：本日原research wrapper终态与有效model roundtrips单列；10:25 ENOSPC缺失checkpoint及旧缺窗不回放，后续成功不补旧样本。authority0模型不是APP成交/利润。；状态 repaired。 周度 verify：本周研究原报告可成功，但12-07/12-11 ENOSPC原checkpoint未提交；not_started/NON_TRADING_DAY旧修复分支未因成功报告获得自然验收。；负责人 xiaocao-daily-eod / xiaocao-weekly-deep-review；下一步 原研究owner保存每窗真实终态、缺证与零动作；不回放缺窗。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `inherited-buy-economic-isolation-adoption`（2026-11-02–2026-12-11，30 次）：本晨fresh submit_origin_bound v2精确核验，旧688028 futurehold/exposure0；独立600839实际BUY3600成交是本日自然准入样本，旧UNKNOWN未被关闭。EOD仅面向预计12-14经济评估，下一原晨重新生成datedv2/adoption。；状态 observed。 周度 continue：本周fresh dated v2原CLAIMED起源绑定+独立新BUY自然采用，旧hold/exposure0；UNKNOWN、同代码与最终会计未核保留。；负责人 original APP morning owner；下一步 下一日期用完整当前持仓扣owned界定未归属上界；缺范围证明只停受影响新BUY。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `kol-source-decision-consumer-links-unknown`（2026-10-27–2026-12-11，32 次）：原APP conditional_first_v2 deferred/KOL_CURRENT_PUBLICATION_FAILED，独立审核changes_required，未采纳新policy；原ACTIVE基线成交。EOD仅receipt/hash审计，无正文重审/新模型/发布。既有低位定性比较与来源完整性缺证不因当前一只ACTIVE消失。；状态 observed。 周度 deepen：12-07新增analyst_judgment五项接口与风险预算归属已有代码/审查；12-10/11实际独审拒绝草案当前事实一致性，新policy未发布，APP独立基线执行/Paper kill0，工程扩展尚非KOL收益。；负责人 existing remote KOL writer / next sparse claim owner；下一步 原source/判断owner在原预算修正具体准备→当前草案的语义一致性，核正式审核/发布/采用；不得晚发或重读重做来源来造历史样本。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `local-storage-capacity-atomic-state-write`（2026-11-26–2026-12-11，12 次）：本日09:34原T消费者与10:25research实际ENOSPC；原10:25 owner清268440400字节闲置HTTPcache并fsync/同token ACK，未重放缺失样本。本EOD初始free=460451840、审计时=461778944，未额外清理。容量预算/增长治理仍open。；状态 open。 周度 deepen：12-07研究state及T、12-10ACK、12-11研究/T反复errno28；本周唯一weekly初余261MiB，本owner清14日前HTTP对象536875393字节后约926MiB并原runner成功。只证当前可写，原缺窗和持续增长/容量预算仍未闭环。；负责人 device storage owner; original research/morning owner verifies free capacity；下一步 runtime/storage owner在下个高写窗口前核原子写所需实际峰值、可用空间和增长来源；保留不可变证据/模型/会话，不把短清cache当长期完成。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `morning-conditional-first-v1-adoption`（2026-11-05–2026-12-11，27 次）：原conditional_first_v2 2026-12-11T09:25:57.757259+08:00→2026-12-11T09:27:04.538386+08:00，deferred/KOL_CURRENT_PUBLICATION_FAILED；独立审核拒绝，未采纳新政策，独立基线照常准入。；状态 observed。 周度 deepen：12-11请求09:25:57.757→09:27:04.538 deferred/KOL_CURRENT_PUBLICATION_FAILED，独审changes_required；不是完成中性政策。当前基线ACTIVE仍独立成交。；负责人 original shared-source owner; original APP/Paper consumers; existing conditional-first repair owner；下一步 原准备/判断owner修具体当前事实、条件scope和exact input绑定；原消费者只核事实与正式独审，预算不延长。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `morning-current-risk-request-json`（2026-11-04–2026-12-11，28 次）：本日原请求/风险元数据结构有效，但原独立审阅changes_required；结构校验不替代当前判断，EOD不越权修来源语义。；状态 repaired。 周度 verify：请求/风险JSON可读已修，但12-11独审仍拒绝语义一致性；有效序列化不能代替当下判断或风险授权。；负责人 existing original APP/Paper repair and KOL current-review owners; EOD observes；下一步 保留原request/账户风险/审核hash，下一原路径验真实接受与消费。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `morning-dependency-and-support-observability`（2026-10-29–2026-12-11，31 次）：原会话09:00 unlock未尝试，session reset首次finish账户未证，后续同请求09:12:55.616 recovered；最早同owner app_boundary passed=2026-12-11T09:24:01.116274+08:00，最新heartbeat=2026-12-11T09:25:33.268161+08:00。10:25原APP snapshot incomplete恢复只读surface，不重放旧checkpoint；无合法same-slot resume的能力缺口保留。；状态 open。 周度 deepen：12-11会话原同请求09:12:55恢复，最早owner-bound09:24:01passed与09:25:33heartbeat分列。10:25ensure_native_ready在incomplete前置终止，后只读surface恢复没有同槽resume；原probe完整payload未由该终态证明，不能凭状态猜修或放宽绑定。；负责人 original morning repair owner / next natural owner；下一步 原APP恢复owner保存故障probe/同账户恢复原件，确认可用的原预算/零效果continuation边界；历史槽不得复活，下一原槽核真实前置。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `morning-incident-audit-legacy-pre-submit-intents`（2026-11-04–2026-12-11，28 次）：6组source/test/installedruntime与11-11合法94PASS stdout/exit/version/time相同，本轮消费回执未重测；fresh隔离旧预留0与新600839自然准入分列，旧UNKNOWN/claim保留。；状态 repaired。 周度 continue：旧94PASS与六组代码/安装原件持续匹配，当前新的origin-bound v2自然采用；未claim意图与可能副作用单不混淆。；负责人 existing original APP/Paper repair and KOL current-review owners; EOD observes；下一步 沿原始CLAIMED和完整新日期持仓核边界；UNKNOWN与claim不重置。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `paper-b-first-minute-high-source-acceptance`（2026-10-29–2026-12-11，31 次）：本日原首分钟HIGH捕获存在并hash核对；唯一ACTIVE仍因BookA5exitday-6.16%<-5% killfactor0无BUY，无新成本消费样本。旧跨首分钟末边界缺口保留。；状态 verified。 周度 continue：12-08与12-11捕获/报价和事前席位均在；两天批准shares0/BUY0来自原killfactor0。旧12-02 HIGH跨边界缺证另列，没新增真实HIGH成本消费样本。；负责人 original morning repair owner / next natural owner；下一步 保留首分钟真实HIGH压力基准、原proof和缺证分母，不改为VWAP/限价或补记。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `paper-eod-mark-risk-freshness`（2026-11-02–2026-12-11，30 次）：Paper A/B/T现金等式与pending txn逐项核验，B空仓、T三lot本日fresh mark单列；10份immutable risk canonical有效。REDUCED deploy0.5与performance killfactor0是两个门。；状态 observed。 周度 continue：Paper B123393.87现金十日无BUY，T27233.35三原lot fresh，A/B/T现金方程及pending检查保持；风险REDUCED0.5与A性能kill0独立。；负责人 next original Paper morning / risk writer；下一步 核open lot经济身份/quote clock和账户版本，不拼接过期估值。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `paper-historical-repricing-cash-after-provenance`（2026-11-06–2026-12-11，26 次）：历史17BUY/0.33费用桥及授权缺口保留；今天现金等式不补旧授权，不回溯重价/改cash_after。；状态 observed。 周度 needs_evidence：17历史BUY重价/0.33桥和授权原件缺口不因今日账平关闭。；负责人 original Paper evidence/migration owner; xiaocao-weekly-deep-review；下一步 历史证据owner仅补原迁移授权/终态，保留原价格、cash_after及曲线。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `paper-kol-preview-nonfinite-legacy-ledger`（2026-11-04–2026-12-11，28 次）：原Paper独立review rejected，无新policy；原ACTIVE但killfactor0无BUY，非无机会或KOLalpha。EOD不清锁/语义刷新/改来源与政策。；状态 repaired。 周度 verify：本周独立review rejected与旧非有限数值缺陷不同；Paper无BUY可由原kill0/COLD分别解释，不能称KOL避损。；负责人 existing original APP/Paper repair and KOL current-review owners; EOD observes；下一步 保留原失败类别、账本字节和正式审核，不清锁/伪造中性准备。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `sparse-prewake-missing-business-wait`（2026-11-02–2026-12-11，30 次）：4个原sparse claim均need_semantic_review=false/noKOLwork。10:25APP incomplete无当前保护评估，research ENOSPC未提交；原owner恢复只读surface、清闲置HTTP缓存268440400字节并原token degraded ACK，无业务重放。其余三槽完整，不能补10:25观察。；状态 verified。 周度 continue：12-07五缺窗与12-11 10:25原APP不完整/research ENOSPC保留；其余三sparse完整，need_semantic_review=false无KOLwork。原token degraded ACK不是保护完成。；负责人 xiaocao-intraday-monitor-05 / original sparse owner；下一步 下一原poll/claim/串行Paper→APP→research/ACK逐段核时钟与真实覆盖，不补原槽。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `user-low-position-20261207-01-monitor-context`（2026-12-07–2026-12-11，5 次）：原002076100lot已12-08全退，6004671600lot已12-10全退，无这两lot残余保护任务。今日6008393600是独立新lot，T+1/次窗保护与实际费净利另外验收。；状态 repaired。 周度 verify：用户独立002076100股12-08已全退，6004671600股12-10全退；原监控上下文修复有自然退出采用，两个lot无残余。新6008393600股为独立lot，实际费用另待核。；负责人 original user-directed experiment/APP morning repair owner; next natural protective owner；下一步 保持独立实验授权、原预算和原批次分离；不将两旧lot当新增保护任务或扩大探索额度。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `weekly-orders-sidecar-as-terminal`（2026-10-26–2026-12-11，33 次）：本日仅本owner原APP phase=eod archive为业务终态，不用orders/wait sidecar替代。原Weekly frozen responses/readback验证，12-11原Weekly逐项回应。；状态 verified。 周度 continue：本次唯一weekly原PTY到process0、deterministic succeeded/support degraded；原watch9个closing/EOD终态与wait/orders分开，旧未决未由exit0关闭。；负责人 xiaocao-weekly-deep-review；下一步 下一原EOD读本次32回复，下一周仍原gate/原进程；不能以侧件冒充终态。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- `weekly-unresolved-daily-source-missing`（2026-10-27–2026-12-11，32 次）：原Weekly=2026-12-04/responses=31；context=32/errors=0。未决事项跨日跨周保留，原件不足不自动关闭。；状态 repaired。 周度 continue：33份daily/32稳定义务本周完整冻结，errors为空只证现有输入一致；旧缺原件与未决义务跨周保留。；负责人 xiaocao-daily-eod / xiaocao-weekly-deep-review；下一步 下一EOD按本周manifest/ledger实际消费32回应，缺更晚原件仍needs_evidence。 预计12-14须原calendar确认交易日；原APP owner在09:20前核fresh cash/owned/risk、dated submit-origin-bound v2与部署，09:24会话；600839原3600股重新核T+1/可卖/盘口。原预算、同代码与exact-once门不变。；下次 2026-12-18。
- 执行事故复核：本周三BUY(含独立授权100股)/四SELL同单全成，当前600839自有3600；三历史UNKNOWN、五应结算日/61单费用现金待核分开。12-07五无first-business槽、重复ENOSPC与12-11两个保护观察缺口保留。
- 当前修复负责人：original APP/EOD/source/research owners retain their effects; Weekly owns frozen review and read-only validator repair；验收边界：预计12-14由原calendar确认；09:20fresh cash/owned/risk/datedv2与容量、09:24session，600839重新核sellable/T+1；下一原EOD实际消费本次32回应；12-18原Weekly。
- 完整订单、任务轨迹、5 Why 与修复证据：[执行复核](../../docs/reviews/2026-12-11-weekly-execution-review.md)。
- 整体框架复盘（有证据引用的分析，非收益认证）：保留12月7日五项分析者判断接口的有界能力，但本周只证明其工程可表达性，未证明正式采用或收益增量。12月5日至11日固定证据有152个context快照、零新正式KOL决策；最近正式包为11月16日，12月8日APP原基线BUY成交1600股、12月11日APP原晨间回执为受理且零成交，独立同订单EOD链证实09:37:21成交3600股@8.04并于09:46:54读回FILLED，Paper本周无BUY，相关消费均显示KOL_POLICY_EXPIRED。因此关注、候选比较、试仓额度、等待和退出五项都没有可归因的本周KOL股份/持仓变化。模型10万元整资金路径截至12月11日control与no_kol均89465.49元、22次模型成交、估费36.39元；mode_m为96377.57元、4次成交、估费6.43元，差6912.08元伴随18次成交差，优先解释是入口/模式选择与现金暴露，不能归为KOL alpha；本周四账户余额均未变，旧10月28日缺测、实际APP实费/结算与模型时钟差仍在。1/4/12周窗口相互重叠，账户NAV端点和发布/消费计数不是同计划费后配对回报。12月7日已载来源含12月2日A股窄轮动与未核验的AI租金/利率叙事，另含12月6日刘少加密仓位停线；来源各有不同资产与时效，不能按关键词合并成A股减仓或老师给出的数字仓位。下一轮沿用三个9月11日稳定试验编号，只补点时、可成交、成本、资金利用率与反证；不产生策略、参数、资金或执行权限。
- 结论证据：`output/live/flywheel_change_ledger.jsonl`（sha256=d466064102092b1edd8ac0e99ebd28219431485199c81e287fa443f449b360fe）；`output/live/kol_policy/context/32169c0affcbbebc9bc89a39dde7ef0ed1bd193f08988027ca24a0d3d9b1cec3.context.json`（sha256=63ed5c45861d026071d4f47152180bfd8423de643939d3726f976cec5dda695e）；`output/live/kol_policy/decisions/sparse-20261116-1025-both-current-1.json`（sha256=c153718cc6a4736c7f6b890a9be25bab930f42eacdfde23aec451eb00ec100cb）；`output/live/book_b_live_execution/runs/2026-12-07.json`（sha256=3e1e4f1cc29dec27974ff7894b1c16b1b19c9064d785e6c4a1011624274261ab）；`output/live/book_b_live_execution/runs/2026-12-08.json`（sha256=715e84cc9c6e78237146c46dd2a995b337e8ea8043300daff5b1454250b68973）；`output/live/book_b_live_execution/runs/2026-12-11.json`（sha256=48a3c26e37b89fae2606a9916fd6bca5ecf9fc4c668fd77bf4b1ef8f9dc89184）；`output/live/paper_decision_support/consumption/b7dd5c8d2c17fecd159d4879fa954b0ee0fe7072b04c55238ccf2415b662efb0.json`（sha256=a5153b506c2dcefce7d458194033970ccbccaafa4c6a705b1b4a85fc8b279e59）；`output/live/paper_decision_support/consumption/22d5cc2b451a01e89a92322ec3993794bd6f8061662f8b8c46944b272b39ac2e.json`（sha256=2fd608da28ff07598a8a28d3ca15b6648b7cdb342dce06fe2e99f063ba7c3b72）
- 待核证据：同一冻结候选、同本金和风险预算的 no-KOL/current/challenger 整手可成交、退出、双费用、闲置现金时间积分与回撤配对；10月28日晨间模型原件仍缺。；正式 policy 的 source/评估/请求开始结束/独立审核/发布/到期/首次合法消费/原计划/订单/成交/实费逐笔链；本周零新发布，不能构造 analyst_judgment 实际效果。；12月11日 APP 原订单6000060同订单3600股@8.04成交已由后续EOD/事件链证明；其实际费用、现金差额和历史 APP 结算缺口仍需独立对账。；登记源之外的远端完整发现与363份未载正文报告；12月2日A股与AI观点的市场/行业即时条件、刘少12月6日加密交易停线对A股的相关性未证明。；按作者共同事件和市场阶段聚类的独立OOS，以及最大赢家/亏损剔除、正反错失机会和模型请求延迟分段，尚不足以判KOL增量。
- 比较框架：无 KOL 基线 / 现行有界 KOL / 挑战者；分别检查入口过滤、模式和资金利用率。
- 纸实逐账户分开；1/4/12 周重叠窗口不是独立样本。小样本不宣称因果胜率或稳定收益，不自动推广实盘。
- 旧试验跟进：3 项需先复核（历史状态仅为报告声明），再决定本周最多三个槽位；不自动启动。

## 投资判断与下一次验证

- 本周新观察：本周最大单笔延续亏损为12-04红宝丽2000股7.13→12-07首可卖保护窗口6.14，gross-1980，较12-04mark6.71新增-1140。首次份额决策是原ACTIVE两模式各25%分配，原mode_return_raw为正；故非正mode-cash不能解释这笔。中孚同批退出gross-1183，但较上周标记修复+312；配对总量和T+1不能被单日市场方向或工程守规替代。竞争解释包括市场暴露、入场选择、隔夜跳空和原止损时钟，原精确替代/可执行退出比较仍缺，不足形成新独立可检验且不重复注册的命题。当前selected自12-07缺资金流，无法把本周条件0差验证fill-asymmetry；两个原ID继续，new_ids为空。
- entry-clock-fill-asymmetry｜在原入选09:46研究中，延后臂相对早臂的主要净差来自两时点可成交集合不同，而非双方均成交等量的入场价格。  本周补证后再判。本周selected记录成熟数4，但12-07首个未证cashflow使完整资金归因中断，12-08条件对照零成交不计新有效机制样本；12-11仍开。原20个12-07起新成熟机会的独立现金对照/共同等量分解未被当前冻结证据证明，旧探索3机会不能重用为确认。
  - 其他解释：共同成交股票的纯价格差、市场方向或单一异常亏损日足以解释全部差额；新成交集合本身没有持续影响。  可证伪条件：把2026-12-07起首次20个新成熟原机会分为共同等量、晚独有、早独有及容量/现金差异，正常/压力成本下若晚独有项均不足累计绝对差额的一半，或删最大日期后净差方向主要仍由共同等量项解释，则本主导机制假说不成立；零成交与未平仓不当成熟证据。
  - 下次判断：12-18原研究owner用未来原始窗口提供两成本现金对照与共同/早独有/晚独有/容量现金分解，独立重算；12-07缺原执行流持续unresolved，不回放。既有paper-protocol工作项保持同路径；原fixed40不改。  xiaocao-weekly-deep-review / existing entry-clock research owner，2026-12-18。
- mode-cash｜仅把买前同模式可成交绝对收益非正的原单留现金，能在保留弱市赢家的同时改善扣费后收益。  本周继续 Paper 独立对照。截至12-11十原交易日0实际Paper BUY/0触发/0独立mode window；原/mode_cash/弱市现金和半仓两成本资金收益0%、DD0，删最佳无正样本。弱市内正/非正/未知模式的买入机会分母均0，不能说明策略有效或恢复暂停。
  - 其他解释：现金臂的优势可能只是减少弱市总暴露或错过少数右尾；正收益模式也可能下跌，分配/未成交差异不能冒充模式信号。  可证伪条件：按11-30注册的全原始买入、原退出及100股约束，在2027-01-01分隔的两段资金路径中任一成本不能胜原账户和cash、删最佳后失效或压力回撤恶化，即不转APP；未知模式保留原买入。
  - 下次判断：12-18检查全部原机会与缺证；原2027-01-01分期/2027-01-29固定研究门保留。现阻塞为0真实BUY和无两个独立前瞻期；原Paper研究/Weekly负责。  xiaocao-weekly-deep-review / original funded Paper observer，2026-12-18。
- [负责人办理记录](../../.scratch/weekly-deep-review/2026-12-04/paper-protocol-entry-clock-fill-asymmetry-fbc2a8eb9704.md)

## 数据证据与方案比较

- 输入清单 sha256=`7a735564c2e7b04c4fea465a6e7ca262a61bfc5d35d841ee441b45d7f0c4cf4b`；捕获 1790 个文件；缺失模式 5 项。
- 结论只约束已保存样本，不自动升级策略；配对 A/B 出场差不解释为 KOL 选股 alpha。

| 比较 / 方案 | 结论 | 样本 | 净收益均值 | 成本均值 | OOS | 判断/执行秒 |
|---|---|---:|---:|---:|---|---|
| 未提供 / baseline_no_kol | 证据不足 | N/A | N/A | N/A | N/A | N/A/N/A |
| 未提供 / current_bounded | 证据不足 | N/A | N/A | N/A | N/A | N/A/N/A |
| 未提供 / kol_challenger | 证据不足 | N/A | N/A | N/A | N/A | N/A/N/A |

### 已记录假设与研究运行

- `A_kp_star`：历史记录 REJECTED（2026-10-16T15:15:00）；本次复核 证据不足；n_days=84，train/test=1.353824/-0.086429。
- `B_vb_star`：历史记录 REJECTED（2026-10-16T15:15:00）；本次复核 证据不足；n_days=84，train/test=1.102407/0.099805。
- `XH-016`：历史记录 REJECTED（2026-06-21T22:52:29）；本次复核 证据不足；n_days=12，train/test=-1.164235/0.899037。
- `XH-001`：历史记录 REJECTED（2026-06-21T22:52:29）；本次复核 证据不足；n_days=11，train/test=-1.420846/0.634824。
- `XH-011`：历史记录 REJECTED（2026-06-21T23:16:47）；本次复核 证据不足；n_days=104，train/test=-1.520804/-0.824224。
- `XH-017`：历史记录 REJECTED（2026-06-22T09:43:51）；本次复核 证据不足；n_days=258，train/test=-0.263952/-0.361687。
- `XH-013`：历史记录 REJECTED（2026-06-22T09:51:40）；本次复核 证据不足；n_days=195，train/test=0.137035/-1.913247。
- `XH-013b`：历史记录 REJECTED（2026-06-22T10:47:08）；本次复核 证据不足；n_days=31，train/test=-0.121354/-0.193822。
- `XH-037`：历史记录 PASS（2026-06-30T21:31:08）；本次复核 证据不足；n_days=114，train/test=3.682124/4.266669。
- `C_mode_rotation_k_survivors`：历史记录 REJECTED（2026-08-14T15:26:12）；本次复核 证据不足；n_days=29，train/test=3.472752/0.657456。
- `D_qibao_benchmark_paper_promoted`：历史记录 REJECTED（2026-07-17T15:29:18）；本次复核 证据不足；n_days=11，train/test=0.245325/-3.010903。
- `T_trend_L60_R20_M3`：历史记录 REJECTED（2026-07-03T15:42:46）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `T_trend_L60_R30_M3`：历史记录 REJECTED（2026-10-30T15:15:20）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `T_trend_L60_R40_M3`：历史记录 REJECTED（2026-07-03T15:42:46）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `T_trend_L60_R60_M3`：历史记录 REJECTED（2026-07-03T15:42:46）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `T_trend_L20_R20_M3`：历史记录 REJECTED（2026-07-03T15:42:46）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `T_rotation_L60_R30_M3_W20_K5`：历史记录 REJECTED（2026-10-30T15:15:20）；本次复核 证据不足；n_days=N/A，train/test=N/A/N/A。
- `aux_gray_n_fixed`：历史记录 REJECTED（2026-07-10T20:17:02）；本次复核 证据不足；n_days=9，train/test=-0.226526/-2.259637。
- `aux_gray_relay1_fixed`：历史记录 REJECTED（2026-07-10T20:17:09）；本次复核 证据不足；n_days=25，train/test=0.723968/-1.135733。
- `E_ai_intelligence_short_factor`：历史记录 REJECTED（2026-10-30T15:15:10）；本次复核 证据不足；n_days=31，train/test=0.981345/-1.319659。
- 研究 `output/research/runs/aux-gray-n-fixed-2026-07-10/manifest.json`：记录 REJECTED，本次 证据不足；缺口：paired_cost_fill_chronology_comparison_missing。
- 研究 `output/research/runs/aux-gray-relay1-fixed-2026-07-10/manifest.json`：记录 REJECTED，本次 证据不足；缺口：paired_cost_fill_chronology_comparison_missing。
- 研究 `output/research/runs/c-mode-rotation-k-survivors-executable-2026-08-07/manifest.json`：记录 REJECTED，本次 证据不足；缺口：paired_cost_fill_chronology_comparison_missing。

### 纸面成交证据与资金口径

- 12w：独立入场 46，记录窗口标签 46（原窗口待证），fallback 0（0.0%），全部代理 0，未知 0；本表标签均不进入可执行确认，对照实验原件另行验证。
- 1w：独立入场 0，记录窗口标签 0（原窗口待证），fallback 0（N/A），全部代理 0，未知 0；本表标签均不进入可执行确认，对照实验原件另行验证。
- 4w：独立入场 5，记录窗口标签 5（原窗口待证），fallback 0（0.0%），全部代理 0，未知 0；本表标签均不进入可执行确认，对照实验原件另行验证。
- APP 已保存会计观测 60 份；资金划拨不计利润，缺完整净值/现金流/实际费用时不计算账户收益。
- 会计观测 2026-10-27T01:28:36.139000+00:00：净投入 65845.40，标记净值 65159.65，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-03T07:23:39.959000+00:00：净投入 65845.40，标记净值 62171.43，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-11T07:20:57.983000+00:00：净投入 65845.40，标记净值 59160.79，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-17T07:18:00.931000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-18T07:16:32.236000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-29T07:15:53.603000+00:00：净投入 65845.40，标记净值 65159.65，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-21T01:31:08.677000+00:00：净投入 65845.40，标记净值 68226.84，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-15T07:20:03.515000+00:00：净投入 54462.04，标记净值 56357.60，累计盈亏 N/A，已实现/浮动 1895.56/0.00；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-10-20T01:31:47.456000+00:00：净投入 65845.40，标记净值 67639.84，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-03T07:16:44.181000+00:00：净投入 65845.40，标记净值 66816.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-09-29T07:46:17.739000+00:00：净投入 54462.04，标记净值 53704.28，累计盈亏 -757.76，已实现/浮动 -1329.59/571.83；费用 estimated_plan_rate，状态 reconciled（已保存观测，未认证收益）。
- 会计观测 2026-11-20T07:16:37.801000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-22T01:30:40.511000+00:00：净投入 65845.40，标记净值 65643.23，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-23T01:31:45.282000+00:00：净投入 65845.40，标记净值 65085.93，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-24T07:16:32.467000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-19T07:17:01.846000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-01T07:20:48.337000+00:00：净投入 65845.40，标记净值 64474.08，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-06T07:15:32.748000+00:00：净投入 65845.40，标记净值 66816.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-09T07:18:34.182000+00:00：净投入 65845.40，标记净值 66816.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-30T07:22:19.455000+00:00：净投入 65845.40，标记净值 64416.09，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-07T07:20:52.962000+00:00：净投入 65845.40，标记净值 59017.74，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-09-29T07:46:17.739000+00:00：净投入 54462.04，标记净值 53704.28，累计盈亏 -757.76，已实现/浮动 -1329.59/571.83；费用 estimated_plan_rate，状态 reconciled（已保存观测，未认证收益）。
- 会计观测 2026-10-15T01:36:25.013000+00:00：净投入 54462.04，标记净值 56357.60，累计盈亏 N/A，已实现/浮动 1895.56/0.00；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-11-25T07:25:01.063000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-09T07:21:44.222000+00:00：净投入 65845.40，标记净值 59996.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-09-29T07:46:17.739000+00:00：净投入 54462.04，标记净值 53704.28，累计盈亏 -757.76，已实现/浮动 -1329.59/571.83；费用 estimated_plan_rate，状态 reconciled（已保存观测，未认证收益）。
- 会计观测 2026-10-19T01:37:16.622000+00:00：净投入 65845.40，标记净值 68770.17，累计盈亏 N/A，已实现/浮动 1895.56/1029.21；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-11-12T07:17:18.938000+00:00：净投入 65845.40，标记净值 67013.64，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-23T07:15:26.462000+00:00：净投入 65845.40，标记净值 65085.93，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-20T07:16:23.521000+00:00：净投入 65845.40，标记净值 68623.84，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-09T06:45:04.837000+00:00：净投入 54462.04，标记净值 58415.26，累计盈亏 N/A，已实现/浮动 -1156.95/5131.10；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-10-26T01:26:43.205000+00:00：净投入 65845.40，标记净值 65008.93，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-27T07:16:05.869000+00:00：净投入 65845.40，标记净值 65159.65，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-26T07:25:19.773000+00:00：净投入 65845.40，标记净值 60348.36，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-09-30T07:22:21.651000+00:00：净投入 54462.04，标记净值 53372.04，累计盈亏 N/A，已实现/浮动 -846.21/-236.39；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-10-13T07:16:32.855000+00:00：净投入 54462.04，标记净值 59745.10，累计盈亏 N/A，已实现/浮动 5283.06/0.00；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-10-08T07:21:52.104000+00:00：净投入 54462.04，标记净值 53291.26，累计盈亏 N/A，已实现/浮动 -1156.95/0.00；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-12-04T07:26:43.406000+00:00：净投入 65845.40，标记净值 59833.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-16T07:18:51.290000+00:00：净投入 65845.40，标记净值 64184.35，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-10T07:16:50.124000+00:00：净投入 65845.40，标记净值 66188.95，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-08T07:19:58.044000+00:00：净投入 65845.40，标记净值 59468.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-16T08:03:28.059000+00:00：净投入 65845.40，标记净值 68616.17，累计盈亏 2770.77，已实现/浮动 1895.56/875.21；费用 estimated_plan_rate，状态 reconciled（已保存观测，未认证收益）。
- 会计观测 2026-10-26T07:15:58.479000+00:00：净投入 65845.40，标记净值 65159.65，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-12-10T07:21:27.019000+00:00：净投入 65845.40，标记净值 59739.68，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-16T01:31:46.380000+00:00：净投入 54462.04，标记净值 55768.81，累计盈亏 N/A，已实现/浮动 1895.56/-588.79；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-09-30T06:51:01.818000+00:00：净投入 54462.04，标记净值 53398.04，累计盈亏 N/A，已实现/浮动 -846.21/-210.39；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-11-04T07:15:29.825000+00:00：净投入 65845.40，标记净值 66816.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-16T07:15:54.737000+00:00：净投入 54462.04，标记净值 57232.81，累计盈亏 N/A，已实现/浮动 1895.56/875.21；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-10-19T07:16:16.247000+00:00：净投入 65845.40，标记净值 68217.82，累计盈亏 N/A，已实现/浮动 2393.94/0.00；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-11-23T07:16:40.123000+00:00：净投入 65845.40，标记净值 63123.44，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-27T07:24:43.465000+00:00：净投入 65845.40，标记净值 63462.36，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-13T07:17:37.905000+00:00：净投入 65845.40，标记净值 67013.64，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-05T07:15:49.951000+00:00：净投入 65845.40，标记净值 66816.24，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-30T07:17:21.233000+00:00：净投入 65845.40，标记净值 65159.65，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-09T01:45:43.626000+00:00：净投入 54462.04，标记净值 53345.26，累计盈亏 N/A，已实现/浮动 -1156.95/61.10；费用 estimated_plan_rate，状态 cash_reconciliation_required（已保存观测，未认证收益）。
- 会计观测 2026-12-02T07:20:21.780000+00:00：净投入 65845.40，标记净值 62171.43，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-11T07:16:30.411000+00:00：净投入 65845.40，标记净值 67013.64，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-21T07:16:31.258000+00:00：净投入 65845.40，标记净值 67392.23，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-10-26T01:28:47.784000+00:00：净投入 65845.40，标记净值 65008.93，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。
- 会计观测 2026-11-02T07:16:30.004000+00:00：净投入 65845.40，标记净值 66880.53，累计盈亏 N/A，已实现/浮动 None/None；费用 unknown，状态 unknown（已保存观测，未认证收益）。

生产纸盘观察截至 2026-12-11；最新原记录日期 2026-11-18，相距 23 个自然日。
有效仓 239、未知仓 17、坏记录 0、未成熟仓 3；旧日期/naive 时钟缺时区与可用时点证明。
Book A：有效/闭仓 105/105；有效子集模型买费 241.40，卖费 243.44，闭仓现金净变动 19602.77。
Book B：有效/闭仓 120/120；有效子集模型买费 279.69，卖费 282.46，闭仓现金净变动 25971.00。
Book T：有效/闭仓 14/11；有效子集模型买费 11.76，卖费 8.75，闭仓现金净变动 -2821.96。
同进场 A/B 闭仓配对 66，B−A均值 0.5145 pp；有效分组排除 55（开放 0、未匹配 17、进场不一致 38）；另有未知仓 17。
12w 进场窗口 2026-09-19–2026-12-11：有效 46；最新数据在窗口前=False。
1w 进场窗口 2026-12-05–2026-12-11：有效 0；最新数据在窗口前=True。
4w 进场窗口 2026-11-14–2026-12-11：有效 5；最新数据在窗口前=False。
以上仅为原始现金事实的描述性观察，非组合NAV、APP成交或KOL增益；闭仓选择偏差与未成熟删失仍在。
APP 同限价 DAY 影子截至 2026-12-11，已观察 3 次，截至周末覆盖 True，09:46 减 09:31 的净值差（元）{'normal': None, 'stress': None}，两组尚未平仓 {'0931/normal': 1, '0931/stress': 1, '0946/normal': 1, '0946/stress': 1}，缺失交易日 ['2026-12-07']。
09:45 榜首封板顺延，相对等额现金的参考净值差 None 元，自然观测缺口 ['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11']；APP 小仓回撤观测 {'budget_yuan': 286.09, 'fee_basis': 'actual when complete; otherwise provisional 1bp per side', 'max_drawdown_yuan': 0, 'missing_exposed_dates': [], 'nav_yuan': 3000.0, 'paused': False, 'peak_yuan': 3000.0, 'unvalued_exposures': {}}。
- 2026-12-01 APP 09:46 子单 book-b:2026-12-01:000530.XSHE:BUY:pilot0946，状态 closed，买入/卖出 0/0 股，同量入场节省（估费/实费）{'normal': None, 'stress': None} / {'normal': None, 'stress': None} 元，实际退出相对 09:31 影子的已结净差 {'normal': 112.29, 'stress': 117.29} 元。
- 2026-12-04 APP 09:46 子单 book-b:2026-12-04:002165.XSHE:BUY:pilot0946，状态 gap，买入/卖出 None/None 股，同量入场节省（估费/实费）None / None 元，实际退出相对 09:31 影子的已结净差 None 元。
- 2026-12-11 APP 09:46 子单 book-b:2026-12-11:600839.XSHG:BUY:pilot0946，状态 no_submit，买入/卖出 None/None 股，同量入场节省（估费/实费）{'normal': None, 'stress': None} / {'normal': None, 'stress': None} 元，实际退出相对 09:31 影子的已结净差 {'normal': None, 'stress': None} 元。

### Paper B 盘前席位、首分钟采价与集中度

- 2026-12-07 消费判断优先 0 席，采价名单外 无，未获分配 无，风控前目标权重增加 无。原终端 no_buy。
  采价时优先 0 只，计划内未收到边界报价 无。原终端报告入场成本缺证 无。
- 2026-12-08 消费判断优先 1 席，采价名单外 无，未获分配 无，风控前目标权重增加 无。原终端 no_buy。
  采价时优先 1 只，计划内未收到边界报价 无。原终端报告入场成本缺证 无。
- 2026-12-09 消费判断优先 0 席，采价名单外 无，未获分配 无，风控前目标权重增加 无。原终端 no_buy。
  采价时优先 0 只，计划内未收到边界报价 无。原终端报告入场成本缺证 无。
- 2026-12-10 消费判断优先 0 席，采价名单外 无，未获分配 无，风控前目标权重增加 无。原终端 no_buy。
  采价时优先 0 只，计划内未收到边界报价 无。原终端报告入场成本缺证 无。
- 2026-12-11 消费判断优先 1 席，采价名单外 无，未获分配 无，风控前目标权重增加 无。原终端 no_buy。
  采价时优先 1 只，计划内未收到边界报价 无。原终端报告入场成本缺证 无。
- 累计买入 0 笔，按原模式历史净回报 ≤0 转现金对照 无。缺证据按原买入 无。另有 0 天未核齐原始买入。
- 自 2026-11-30 跟踪漏席且实买加重的原仓，共 0 条待核或已核记录，另有 0 个日期筛查缺证。按原冻结权重及原风控封顶，每条独立核算余款留现金与原量的差额。

### 模式与指数留现金的前瞻资金对照

- 状态 zero_opportunity，原买入 0 笔，非正模式窗口 0 个。
- normal 下原单、模式留现金、指数弱留现金和指数弱减半的累计净收益依次为 +0.00%、+0.00%、+0.00%、+0.00%。
  模式规则在已退出的直接变更单少亏 0.00 元、少赚 0.00 元；尚无可核的去最佳日差额，最大回撤 0.00%。
- stress 下原单、模式留现金、指数弱留现金和指数弱减半的累计净收益依次为 +0.00%、+0.00%、+0.00%、+0.00%。
  模式规则在已退出的直接变更单少亏 0.00 元、少赚 0.00 元；尚无可核的去最佳日差额，最大回撤 0.00%。

### 标杆短线起爆晨间排序

- 2026-12-07 本模式候选均未过门，交易日历已核，发布 2026-12-07T09:25:39.635589+08:00，模式候选 6，全组可比股票/K/P 0/0/0，生产者原星 无，中性顺位 无。
- 2026-12-08 本模式候选均未过门，交易日历已核，发布 2026-12-08T09:25:33.152026+08:00，模式候选 3，全组可比股票/K/P 1/0/0，生产者原星 无，中性顺位 无。
- 2026-12-09 本模式候选均未过门，交易日历已核，发布 2026-12-09T09:25:31.783527+08:00，模式候选 5，全组可比股票/K/P 0/0/0，生产者原星 无，中性顺位 无。
- 2026-12-10 本模式候选均未过门，交易日历已核，发布 2026-12-10T09:25:32.605064+08:00，模式候选 4，全组可比股票/K/P 0/0/0，生产者原星 无，中性顺位 无。
- 2026-12-11 冻结名单无本模式候选，交易日历已核，发布 2026-12-11T09:25:38.774413+08:00，模式候选 0，全组可比股票/K/P —/—/—，生产者原星 无，中性顺位 无。

### Paper 暂停与 APP 尾盘强持的同资金观察

截止 2026-12-11，取证状态 gap。当周冻结来源：output/research/entry_clock_forward/risk_reviews/2026-12-11.json。分组账本、手续费和逐日缺口见计划 pause_and_hold_review。跨权益日的股息、送转与配股另待核实。
- Paper 暂停期 normal：已平仓且证据完整的买入日 0 个，相对现金净差 待结算，未平 1 笔。
- Paper 暂停期 stress：已平仓且证据完整的买入日 0 个，相对现金净差 待结算，未平 1 笔。
- 11 月历史余仓 first_post_0931_ask/stress，状态 closed，相对现金 +1152.06 元。
- 11 月历史余仓 original_verified_high_cost/stress，状态 closed，相对现金 +508.68 元。
- 11 月历史余仓 remove_pause_only/normal，状态 closed，相对现金 +584.59 元。
- 11 月历史余仓 remove_pause_only/stress，状态 closed，相对现金 +1666.82 元。
- APP historical／large_daily_gain：可配对 0 笔，未平 1 笔，隔夜相对尾盘的逐决策净卖款差（元），常规 待结、压力 待结。
- APP natural／near_upper_limit：可配对 0 笔，未平 1 笔，隔夜相对尾盘的逐决策净卖款差（元），常规 待结、压力 待结。

### 盘中买点与低位接力的同资金对照

冻结资料截至 2026-12-11，本周截止日覆盖 True。
- cold 成熟 3 日，累计各对照扣成本净差（元）{'normal/cash': 0.0, 'stress/cash': 0.0}，最近最多 20 次压力成本净差 {'stress/cash': 0.0}，压力回撤 0.00%。
  累计 normal/cash 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 stress/cash 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  待结资金对应买入日 0 个，相关观测窗口有缺口 1 日。
  本周处置 collecting，当前风险项 []。
- relay 成熟 3 日，累计各对照扣成本净差（元）{'normal/cash': 0.0, 'normal/index': 0.0, 'normal/rank': 0.0, 'stress/cash': 0.0, 'stress/index': 0.0, 'stress/rank': 0.0}，最近最多 20 次压力成本净差 {'stress/cash': 0.0, 'stress/index': 0.0, 'stress/rank': 0.0}，压力回撤 0.00%。
  累计 normal/cash 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 normal/index 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 normal/rank 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 stress/cash 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 stress/index 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  累计 stress/rank 已确认 3 日，试验臂／对照臂已结净利 +0.00／+0.00 元。相对净差 +0.00 元，其中正收益部分差额 +0.00 元，亏损减少额 +0.00 元。配对持平 3 日，最好日 2026-12-03 贡献 +0.00 元，尚无正净差日，去最好日后 +0.00 元。
  待结资金对应买入日 0 个，相关观测窗口有缺口 0 日。
  本周处置 collecting，当前风险项 []。
- selected 成熟 4 日，累计各对照扣成本净差（元）{'normal/selected_0931': -2632.26, 'stress/selected_0931': -2879.9}，最近最多 20 次压力成本净差 {'stress/selected_0931': -2879.9}，压力回撤 7.25%。
  累计 normal/selected_0931 有 1 个条件估算机会，模型两臂净利 +0.00／+0.00 元，条件净差 +0.00 元，首个资金路径缺口 2026-12-07。
  累计 normal/selected_0931 已确认 3 日，试验臂／对照臂已结净利 -913.01／+1719.25 元。相对净差 -2632.26 元，其中正收益部分差额 +611.06 元，亏损减少额 -3243.32 元。配对持平 1 日，最好日 2026-11-30 贡献 +611.06 元，最大单日占全部正净差的 100.0%，去最好日后 -3243.32 元。
  累计 stress/selected_0931 有 1 个条件估算机会，模型两臂净利 +0.00／+0.00 元，条件净差 +0.00 元，首个资金路径缺口 2026-12-07。
  累计 stress/selected_0931 已确认 3 日，试验臂／对照臂已结净利 -1342.65／+1537.25 元。相对净差 -2879.90 元，其中正收益部分差额 +115.30 元，亏损减少额 -2995.20 元。配对持平 1 日，最好日 2026-11-30 贡献 +115.30 元，最大单日占全部正净差的 100.0%，去最好日后 -2995.20 元。
  待结资金对应买入日 1 个，相关观测窗口有缺口 1 日。
  本周处置 collecting，当前风险项 ['incomplete_funded_path', 'stress_drawdown']。

### 短线统一流程的前向证据

- 已保存原冻结选择记录 35 日；选择记录不代表独立资金组合已运行。
- 截至 2026-10-21：严格同进场退出 57 对，B−A 均值 +0.6287pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-10-21-fbc59c05d59ece99717c56e96e808db861ed23d9caa5c21ef9b32aa8186427e2.json`。
- 截至 2026-10-23：严格同进场退出 58 对，B−A 均值 +0.6707pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-10-23-c27bc5d617897c4d6d2e65ca70943a2719ef0042a1a061907061b360872a4d41.json`。
- 截至 2026-10-30：严格同进场退出 59 对，B−A 均值 +0.6309pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-10-30-5e3f9a5f7ad6015b2508b6563221afd438a16a809239cb2766a0c7c3ca7194a4.json`。
- 截至 2026-11-06：严格同进场退出 61 对，B−A 均值 +0.6370pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-11-06-5d3e294955ea99c4affdc32d3a7c764a25c50347692a4d99265ee286d2f0188f.json`。
- 截至 2026-11-13：严格同进场退出 64 对，B−A 均值 +0.5900pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-11-13-22fde896aa8e96a95632836b66e0789c7ac813094c33f6866f615c5a8142326a.json`。
- 截至 2026-11-20：严格同进场退出 66 对，B−A 均值 +0.5145pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-11-20-4433629c2bd6a599498c5a82215b2d7e2a318271e0211f9c62ab2187f2f799d5.json`。
- 截至 2026-11-27：严格同进场退出 66 对，B−A 均值 +0.5145pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-11-27-c69b9495164c93d50f26f42a667702fa43543ce36942c1257743add00a03878f.json`。
- 截至 2026-12-04：严格同进场退出 66 对，B−A 均值 +0.5145pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-12-04-38daef6bf3d0ff7b408da1b3425a74547faf73fa503de6a8a47a2d19283bc69d.json`。
- 截至 2026-12-11：严格同进场退出 66 对，B−A 均值 +0.5145pp；仅描述该样本，不自动晋级。证据 `output/research/shortline_comparisons/2026-12-11-b35b13dfe0f312e4eb4ed1c917704b85bdfbf3750bd42d11be3d1d284cb3f42b.json`。

### APP B 独立资金对照（模型成交）

| 账户 | 费用后模型收益 | 未决模型订单 | 估值时间 |
|---|---:|---:|---|
| app_b_control | -10.535% | 0 | 2026-12-11T15:21:27.220411+08:00 |
| mode_m | -3.622% | 0 | 2026-12-11T15:21:27.220411+08:00 |
| no_kol | -10.535% | 0 | 2026-12-11T15:21:27.220411+08:00 |
| open_limit | -9.829% | 0 | 2026-12-11T15:21:27.220411+08:00 |
- 2026-10-23 APP 与资金对照：资金分配。
- 2026-10-26 APP 与资金对照：资金分配。
- 2026-10-27 APP 与资金对照：资金分配。
- 2026-10-29 APP 与资金对照：资金分配。
- 2026-10-30 APP 与资金对照：APP 最终计划缺证。
- 2026-11-02 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-03 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-04 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-05 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-06 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-09 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-10 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-11 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-12 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-13 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-16 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-17 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-18 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-19 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-20 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-23 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-24 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-25 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-26 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-27 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-11-30 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-01 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-02 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-03 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-04 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-07 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-08 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-09 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-10 APP 与资金对照：计划经济字段一致，成交未证明一致。
- 2026-12-11 APP 与资金对照：计划经济字段一致，成交未证明一致。
缺少原 morning 观察日：2026-10-28
缺少 EOD 估值日：2026-10-28
模型成交和盘后时序单独标注；缺证与完整日期分母保留，晋级仍需研究门和人工决策。

## 仓位、整单与 11 月 27 日历史模拟仓位

- APP 原单拆时三臂。三份分配、原整单/早腿+child/早腿+cash身份保留；0child fill，12-04退出缺窗、12-11原腿及影子未平；无完整共同可执行退出与额外最低佣金对照。 负责人 xiaocao-weekly-deep-review / original research owner，下次复核 2026-12-18。
  - normal：截至2026-12-11，whole_order3分配0child、12-04退出12-07原窗口缺证且12-11未平；原12-04 APP多信号批次2lot虽已卖出，原共同队列/三臂含费完整资金对照未证。未按有利价格补造成交。
  - stress：截至2026-12-11，whole_order3分配0child、12-04退出12-07原窗口缺证且12-11未平；原12-04 APP多信号批次2lot虽已卖出，原共同队列/三臂含费完整资金对照未证。未按有利价格补造成交。
- APP 多信号仓位。12-04两股原批次12-07已实际退出，保留gross-3163与原目标/拆前后量；半仓两臂仍缺原共同队列/费用及完整可执行现金比较。本周新自动buy日各单模式，不造多信号机会。 负责人 xiaocao-weekly-deep-review / original research owner，下次复核 2026-12-18。
  - normal：截至2026-12-11，whole_order3分配0child、12-04退出12-07原窗口缺证且12-11未平；原12-04 APP多信号批次2lot虽已卖出，原共同队列/三臂含费完整资金对照未证。未按有利价格补造成交。
  - stress：截至2026-12-11，whole_order3分配0child、12-04退出12-07原窗口缺证且12-11未平；原12-04 APP多信号批次2lot虽已卖出，原共同队列/三臂含费完整资金对照未证。未按有利价格补造成交。
- Paper B 多信号仓位。本周五原签名结果和BUY journal均0新买入，累计十日0；两有优先席位日受原kill0，非实际持仓或减半样本。 负责人 xiaocao-weekly-deep-review / original research owner，下次复核 2026-12-18。
  - normal：2026-12-08/12-11原优先席位分别1只，实际批准与BUY均0、累计十日0BUY；这不是零入选信号。当前no-opportunity读取器要求无selected且不能凭原消费路由读回，故原/两种半仓资金对照仍无已成交lot，不提交虚构net。
  - stress：2026-12-08/12-11原优先席位分别1只，实际批准与BUY均0、累计十日0BUY；这不是零入选信号。当前no-opportunity读取器要求无selected且不能凭原消费路由读回，故原/两种半仓资金对照仍无已成交lot，不提交虚构net。
- 克来机电 700 股。11-27历史700股于11-30原支持退出闭合；原normal/stress+1893.89/+1837.88保留，非当前自然账户/APP利润。 负责人 xiaocao-weekly-deep-review / original research owner，下次复核 2026-12-18。
  - normal：已结 +1,893.89 元，剩余 0 股
  - stress：已结 +1,837.88 元，剩余 0 股
- 金丹科技 400 股。11-27历史400股11-30退出闭合；normal/stress+1989.24/+1939.64，原周五标记保留，非APP利润。 负责人 xiaocao-weekly-deep-review / original research owner，下次复核 2026-12-18。
  - normal：已结 +1,989.24 元，剩余 0 股
  - stress：已结 +1,939.64 元，剩余 0 股
- APP 原单拆出 100 股本周处置 reconcile_evidence。三份授权分配/10上限、0子单成交；12-01+112.29/+117.29为留现金少亏，12-04缺12-07退出窗口导致原净差null，周读取器忽略exit_gaps误报mismatch，原计划不改。12-11原腿未核清no_submit，shadow未平。风险3000/286.09原门与actual fee缺口保持。 负责人 original APP morning executes; original DAY research reconciles; weekly review，下次复核 2026-12-18。
- 封板顺延对现金本周处置 reconcile_evidence。11-30至12-11十自然日均有原排名/执行覆盖缺口，dated partial0不代表资金净差0；全路径未知，没有可推广净胜cash。 负责人 existing entry-clock relay-walkdown research owner; weekly review，下次复核 2026-12-18。

## 需要你看/确认的事项

- **继续取证** `weekly-evidence-20261211`：补齐原研究资金证据并保持既有决策门
- **本地工作区提醒，不是策略判断**：有 112 个本来就 dirty 的可改路径，本周自动化不会碰它们。样例：kronos_screen/HYPOTHESES.jsonl, reference/experience/transcripts/2026-09/2026-09-13_lv_xiaotong_review_course136_f9b629a9.txt, reference/experience/transcripts/2026-10/2026-10-05_lv_xiaotong_review_514e6857.txt, reference/experience/transcripts/2026-10/2026-10-07_liushao_jujiying_article.md, reference/experience/transcripts/2026-10/2026-10-08_lv_xiaotong_review.txt；另有 107 个。

## 这批转录给我的启发
- 本周没有新的高信号转录启发。

## 已经改进/沉淀到哪里
- 没有新的知识层变更。

## 上期试验与失败跟进（先于新增试验，未记录不等于完成）

- `weekly-2026-09-11-baseline_no_kol`：续用9月11日稳定编号，在同一冻结、10万元、整手、费用、B分阶段退出和风险预算下比较app_b_control与no_kol完整资金路径；分别报告实际APP与模型差异、现金时间积分、开仓与左尾。
  - 历史状态：draft_pending_parent_review；本周复核状态：pending_review；原复核日：2026-12-11。
  - 跟进结论（报告声明）：本周隔离模型control与no_kol均维持89,465.49元、22模型成交及36.39元估费，11月27日至12月4日没有模型经济分叉。APP同期有11月30日、12月1日、12月4日共四笔原始BUY成交；12月2日手工持仓冲突停单。APP与模型的账户、时钟、风控和成交等价性未建立，不能把模型相等判为KOL无用或把APP成交归KOL。原10月28日缺测仍在。
  - 回滚：本轮未启动且生产基线不变。后续研究先锁代码/数据/参数和隔离输出版本，撤回变体并保留失败/回滚证据，不触及正式freeze、账户或安全门。
  - 固定来源：`output/live/flywheel_change_ledger.jsonl`；复盘日期 2026-12-04；state sha256=8b73016661c25e5a50acd136ac2170f227d7b4884a3bc522ec4e6fb6aea8540c。
- `weekly-2026-09-11-current_bounded`：续用9月11日稳定编号，按来源—评价—请求/独立审阅—发布—有效期—首个合法消费—原计划—订单/成交逐节点量化当前叠加；每次零新增风险须有当时确有合法新增BUY的分母及可成交错失收益。
  - 历史状态：draft_pending_parent_review；本周复核状态：pending_review；原复核日：2026-12-11。
  - 跟进结论（报告声明）：本周无新正式KOL决策，11月16日包在APP与Paper晨间均过期；APP四个本周已成交BUY均沿原基线，Paper零BUY由kill_factor=0、12月2日源边界失败和12月3日无合格席位解释，未见有界KOL改变股份。12月4日登记投影363报告均未载正文、current状态观点779但短线current_support为0，远端仅registry_only；晨间当前条件未证而defer，无模型派发或发布。不能从叙事或过期引用补造真实政策。 12月4日002165原2100股有已封存2000早段+100股09:46子单；子单未提交且普通腿仍需原claim对账，不得把早段2000读回冒称整单或KOL效应。
  - 回滚：本轮不改TTL、调度或执行门；后续隔离遥测须版本化，撤回时保留原事件与失败，不放松来源复核、独立审核、freeze和资金门。
  - 固定来源：`output/live/flywheel_change_ledger.jsonl`；复盘日期 2026-12-04；state sha256=8b73016661c25e5a50acd136ac2170f227d7b4884a3bc522ec4e6fb6aea8540c。
- `weekly-2026-09-11-kol_challenger`：续用9月11日稳定编号，在既有app-b-forward-funded-v1中继续原E控制与mode_m完整资金观察；入口外或不同COLD规则先独立预注册且仅authority=0。当前primary权限与模型not_applied权限口径分别保留，UNKNOWN、T和正式执行门不变。
  - 历史状态：draft_pending_parent_review；本周复核状态：pending_review；原复核日：2026-12-11。
  - 跟进结论（报告声明）：mode_m截至12月4日模型NAV96,377.57元、4成交、6.43元估费、观测回撤4.77%，control为89,465.49元、22成交、36.39元估费、10.57%观测回撤；6.91208个百分点差距伴随18笔成交差，当前更像选择/暴露问题而非KOL增量。四路模型本周均无经济变化，APP有四笔买入；模型与APP经济等价未证。既有A/B同入口退出配对和旧C-mode REJECTED不能替代完整资金OOS。 12月4日09:46分拆子单未提交，独立入场时钟研究的稀疏负差不能当KOL或真实APP子单alpha。
  - 回滚：本轮未启动，候选authority=0；后续研究先固定隔离输出及版本恢复点，撤回变体而保留反证，不触及正式账户、freeze、参数或资本钥匙。
  - 固定来源：`output/live/flywheel_change_ledger.jsonl`；复盘日期 2026-12-04；state sha256=8b73016661c25e5a50acd136ac2170f227d7b4884a3bc522ec4e6fb6aea8540c。

## 整体框架试验槽位（待取证与设计，不是合格变更候选）

- 目标：续用9月11日稳定编号，在同一冻结、10万元、整手、费用、B分阶段退出和风险预算下比较app_b_control与no_kol完整资金路径；分别报告实际APP与模型差异、现金时间积分、开仓与左尾。
  - 证伪条件：多独立交易日的点时可成交、费后OOS若显示现行KOL相对no-KOL在同风险暴露下有稳健收益或左尾改善且非单日/单票/来源驱动，则推翻无KOL足以解释表现；若仍无政策作用或合法成交，不判因果。
  - 必要证据：冻结原件/正式政策/首个合法消费及相同资金费用模型；现有十个已观测晨间日之外的多日OOS完整本金、现金、开仓、未知、未成交、B退出与左尾；保留10月28日缺测，未来原自然日补足完整观察；按作者事件和市场阶段聚类，报告资金时间积分、可成交错失上涨与费用敏感性；APP实际订单/成交/费用独立验真，不把模型收益当APP收益
  - 回滚：本轮未启动且生产基线不变。后续研究先锁代码/数据/参数和隔离输出版本，撤回变体并保留失败/回滚证据，不触及正式freeze、账户或安全门。
  - 本次跟进（报告声明）：本周固定模型control/no_kol继续同为89465.49元、22模型成交及36.39元估费，12月4日至11日四模型余额均无变化；这只是没有可观察到的模型KOL经济分叉。12月8日APP原基线买入1600股与12月11日原晨间获受理零成交、后续同订单3600股@8.04证实成交的APP原单不等于模型配对样本；Paper零BUY由自身风险/资格门解释。保留10月28日缺测和完整费后、现金时间积分、退出、实际APP订单/实费链缺口，沿原10万元整资金试验继续收证，不把无差异判为KOL无用。
  - 负责人：xiaocao weekly research maintainer；隔离执行仍需既有研究门指定；下次复核：2026-12-18。
- 目标：续用9月11日稳定编号，按来源—评价—请求/独立审阅—发布—有效期—首个合法消费—原计划—订单/成交逐节点量化当前叠加；每次零新增风险须有当时确有合法新增BUY的分母及可成交错失收益。
  - 证伪条件：若有界保护多次晚于唯一合法机会、无可买卖暴露或到期，且费后可成交错失上涨/执行漏损抵消左尾收益，则拒绝现有经济增量；发布或中性包计数不能作收益。
  - 必要证据：同一报告和观点的source_fingerprint、原发布时间、本地接收、冲突/关系和正式source_verification；模型请求/开始/结束、审核、发布、有效期、首个合法消费及对应候选/账户/行情时钟；每个缩量/跳过/退出的实际政策作用、原计划/柜台成交/费用及T+1、整手、现金边界；APP与paper分账；旧消费时钟只读补证和10月30日缺失EOD原回执，不回填过去交易
  - 回滚：本轮不改TTL、调度或执行门；后续隔离遥测须版本化，撤回时保留原事件与失败，不放松来源复核、独立审核、freeze和资金门。
  - 本次跟进（报告声明）：本周无新正式KOL政策，11月16日包在12月8日与11日APP/Paper均显示过期；APP原基线12月8日1600股成交，12月11日6000060原晨间受理零成交，后续同订单EOD链证实09:37:21成交3600股@8.04、09:46:54读回FILLED，不能回填KOL缩量、等待或退出效果。12月7日五轴判断扩展可区分老师原话、分析者自定buy_scale和账户风险上限，相关未解条件按实际效果阻断；但在零正式采用下只属工程能力。已载12月2日A股窄轮动/AI风险与12月6日加密停线来源不同资产、时效与条件，不能合并为当前A股指令。继续核对源、关系/反证、请求/审核/发布/到期、首次合法消费和成交实费逐点链，并量化零风险政策真实可买分母与错失赢家。
  - 负责人：xiaocao weekly research maintainer；lineage补证由原生产/消费owner协作；下次复核：2026-12-18。
- 目标：续用9月11日稳定编号，在既有app-b-forward-funded-v1中继续原E控制与mode_m完整资金观察；入口外或不同COLD规则先独立预注册且仅authority=0。当前primary权限与模型not_applied权限口径分别保留，UNKNOWN、T和正式执行门不变。
  - 证伪条件：若mode_m或入口外挑战在多独立OOS日按同本金、整手、费用、流动性、T+1和共同B退出后不能同时改善机会覆盖与风险调整收益，或优势只来自单一亏损回避、事后赢家、相关来源和缺失标签，则拒绝。
  - 必要证据：全量原冻结与入口外点时候选、每行COLD/UNKNOWN/权限/报价/填单限制及当时可见时钟；mode_m与控制的10万元多日模型资金、费用、现金时间积分、未成交、开仓、回撤和共同B退出；入口外单独authority=0预注册、严格OOS、可成交分钟窗口和错失/新增尾部双向计量；旧C-mode REJECTED与来源冲突作为先验反证；模型结果不能推APP资本/执行权限
  - 回滚：本轮未启动，候选authority=0；后续研究先固定隔离输出及版本恢复点，撤回变体而保留反证，不触及正式账户、freeze、参数或资本钥匙。
  - 本次跟进（报告声明）：截至12月11日mode_m模型现金96377.57元、4模型成交、估费6.43元；control/no_kol为89465.49元、22成交、估费36.39元，mode_m多6912.08元却少18成交，更可能体现模式/入口筛选和较高现金暴露。open_limit模型90171.36元也提示入场时钟/价格限制是独立竞争解释。四路本周均无余额变化，不能将差额外推为12月7日KOL五项判断的增量，更不能拿同入口A/B退出alpha替代整资金路径。保留旧C-mode否证、10月28日缺测、事后赢家和同源叙事相关性，入口外候选只可authority=0另行预注册。
  - 负责人：xiaocao weekly research maintainer；入口完整性研究仅走独立研究门；下次复核：2026-12-18。

## 已自动落地的代码/配置变更
- none
- 独立运行事故修复（不属策略 AUTO_APPLIED）：只读周读取遗漏exit_gaps已定位，按原版本finalize封存后作窄修复/回归/独立评审；原研究exit gap、订单、账户和固定输入不改。临时回收旧HTTP对象仅恢复当前余量，未声称持续容量闭环。；回滚：revert本周报告/读取修复提交；保留原plan、claims、订单/成交、账户与研究原件。。

## 证据来源
- 固定输入清单：scripts/flywheel_selfcheck.py, scripts/flywheel_sweep.py --json --top 30, reference/experience/distill_action_log.jsonl, kronos_screen/HYPOTHESES.jsonl, output/research/*, output/live/pnl_decompose.csv, output/research/paper_vs_market_*.md, output/live/posture_calibration.jsonl, output/live/exit_calibration.jsonl, reference/experience/research_protocols.yaml, output/research/runs/*/manifest.json, git status --porcelain
- KOL 固定复盘输入（仅观察，不增加自动落地权限）：output/live/kol_policy/context/*.context.json, output/live/kol_policy/decisions/*.json, output/live/book_b_live_execution/consumption.jsonl, output/live/book_b_live_execution/book_b_live_decisions.jsonl, output/live/book_b_live_execution/runs/*.json, output/live/kol_policy/account_risk/live_B.jsonl, output/live/paper_decision_support/consumption/*.json, output/live/paper_decision_support/consumption.jsonl, output/live/kol_policy/account_risk/risk_receipts/*.json, output/live/flywheel_change_ledger.jsonl, output/live/kol_policy/requests/*.json, output/live/kol_policy/source_verifications/*.json
- APP 执行固定复盘输入（仅观察，不增加策略自动落地权限）：output/live/daily_execution_review_*.md, output/live/book_b_live_execution/events.jsonl, output/live/book_b_live_execution/runs/intraday/archive/*.json, output/live/book_b_live_execution/settlements/*.json, output/live/book_b_live_execution/capital_policy.json, output/live/book_b_live_execution/capital_flows.jsonl, output/live/book_b_live_execution/accounting_reports/*.json
- 提案数量：1
- 自动落地候选数量：0

## 验证
- Frozen inputs and seven response schemas: PASS
- data_doctor: critical=0 warn=0
- strategy_protocols: PASS 6
- bash -n scripts/auto_daily.sh: PASS
- git diff --check: PASS

## 回滚
- 如果本周有提交：`git revert <commit>`

## 飞轮健康度
- 总体在转：True
- 策略飞轮：open；待处理 PASS=[]
- 知识飞轮：候选 415 / 已测 10 / 已退役 5 / 最老未测 2025-01-09

## 提案文件
- .scratch/weekly-deep-review/2026-12-11/weekly-evidence-20261211.md

## 机器审计明细

完整机器审计（含运行前dirty总计74,625条及20条样例）另存[审计原件](../research/weekly_audit_20261211/report-machine-audit.json)，SHA256 `b64741c63454fd925e508ca6c4b27e6a32c0cffe5d563ffe93ea1a367e1aef15`。完整运行前列表仍在[原计划](../research/weekly_audit_20261211/original-plan.json)的pre_existing_dirty字段。此处只缩短展示，不删改原计划、ledger、WIP或任何账户/研究原件。

读取修复的62项回归与原冻结字节复核通过；源码和测试已打包到本地symlink runtime。原12-04净差仍未知，下一自然weekly采用待证。独立评审、链接、提交与远端读回见[收尾证据](../research/weekly_audit_20261211/closeout.json)。
