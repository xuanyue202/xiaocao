# APP Book B 统一操作流程

适用 APP 服务端仿真短线、原 Paper B 和独立前向研究。规则权威为
[Operating Contract](OPERATING_CONTRACT.md) §1c/§1e/§2a/§4/§6/§10。
Book T 保持趋势体系，不参与短线排名。

当天执行与遗留问题处置按 §1e：分别读取已知限制、修复/采用、旧单正式状态、
当前经济影响和下一窗口就绪。旧单只对账与独立新批次能否执行分开证明；
会计最终性继续独立收口。规则明确、程序实现与自然验收分别留证。

### 遗留订单如何进入当天准入

动态 APP 资金路径在当前账户读取前只分类前日 BUY/SELL，不为查旧单占用冻结等待或
当前独立批次。旧 BUY 必须有 canonical 原 intent、完整事件链、账户绑定及可证明的
价格/数量上界；同一次新鲜账户快照覆盖自有及可能受影响代码。原单明确出现代码、
方向、价格或数量越界等反证时，上界不成立，暂停受影响的新 BUY 并保留故障原因。
同日不确定效果、坏来源和同代码栅栏继续生效。

`inherited_buy_isolation` 同时保留原事件/所有权 head、最大剩余成本和潜在敞口。
普通原生 DAY 委托跨交易日后，未成交部分的未来现金占用为零；当前完整持仓覆盖旧代码
时，潜在历史敞口按当前未归属股数约束，扣除已证明自有数量，多笔旧单共用数量上界。
当前无该股持仓时敞口为零。缺完整持仓证明则保留保守敞口，原生路径未证则沿用原边界。
v2 记录失效及当前数量证明，v1 保持原精确读回。原单 UNKNOWN、claim、同代码门和会计
待核继续保留，当前持仓证明只决定经济约束。
当前 v2 还核验原 submit claim 首次 CLAIMED 回执的原生来源，并记录
`submit_origin_bound=true`。旧 v2 可精确审计，当前准入会重新取得绑定证明；
后续对账回执中的 template 仅标识查询适配器。
新现金上限取 `max(0, min(APP可用, 同快照现金池下界 − 旧单最大剩余成本))`；现金池
下界优先用不低于可用的同快照余额，否则用可用。潜在敞口加入分配约束，不能变成
Book B 自有持仓或资产。为什么同时看现金池与可用：已显示的冻结不能再扣一次，
尚未反映的旧单效果也不能忽略。预留本身不记亏损、资金流或新高，最终盈亏继续待核。

评审等待后刷新未 materialize 的分配；原生整批准备取得的新快照在动作前重新约束
现金、潜在敞口和既有风险上限。已落盘 intent 不改价、不改量；预算变小就停止该批
新增动作。完整风险求值位于 APP lease 之前，lease 内只按原高点收紧风险上限，避免
反向取得风险锁。旧 UNKNOWN、已有 claim 及同代码禁买没有被解除。

当天结果封存并排队发送后，原进程在原绝对截止内用 `reconcile_existing` 核验精确的
`deferred_prior_day_buy_plan_ids` / `deferred_prior_day_sell_plan_ids`。锁等待及 helper
调用共用原截止；该阶段拒绝密码、登录、准备、提交、撤单和拒单弹窗确认。结果写入
独立 `book-b-deferred-reconciliation.v1`，不改开盘回执或重发结果。到点未读及仍 UNKNOWN
分别保留，EOD 继续严格收口；一个 next-owner 文字条目不算接受交接。
可恢复 blocked/failed 只记录延期，立即把机会留给当前修复和合法原预算 continuation；
已有本次 ACK 的后续批次失败先释放批锁并沿原 claim 回读，再封存结果。只有当前业务
确已结束且本次 intent/执行链均已终态，才进入旧历史；汇总 status 单独不能证明完成。
提交调用中断也先从原 intent 找到已落盘 claim，补入原读回列表，不通过再次 execute
探测是否提交。当前读回、清单审计及终态通知的锁等待都受原截止约束；到点只使用已持有
回执。当前 claim 证据尚未读齐时明确未证明，不把它写成零委托，也不改历史通知身份。

EOD 写入不可变 `book-b-incident-dispositions.v1`，分别记录业务权限限制、已加载修复、
旧单服务状态、当前经济影响和下一窗口要求。实际晨间 owner 在 APP 等待前读取并写下
`book-b-incident-consumption.v1`；坏派生指针留存后重建，旧写者不能回滚新指针。
派生写锁争用立即降级，不能卡住准备；接受消费须有实际同日期 runner 锁/进程/Thread，
环境变量同名本身不算交接。视图保留正式执行链已接受的无编号拒单及映射异常拒单，
不自行收紧其终态定义。`admission_authority=none`，金融准入仍读取原订单、账户和风险证据。

跨日无编号 claim 按原日期查询历史，并先排除原提交基线再验证唯一增量。完整空表也
只证明一次查询观察，不直接把旧单判成拒绝/撤销。当前 helper 没有本次异步响应完成
见证的空表仍为 incomplete；稳定多读、延时或切换锚点不能补造完成证明。这一来源
缺口不能替代上述当天独立交易的经济判断。

自然验收由原晨间进程在业务封存及原预算历史读取后自动写入
`runs/repair_acceptance/<run_id>.json`，并由晨间 pipeline 绑定原 archive 哈希读回。
为什么放在业务后：验收不能成为新的开盘依赖。回执分别记录实际持锁 owner、已加载
代码、不可变处置消费、当日账户观察和准入是否实际走到；没有遗留分支记为未触发，
证据缺失/被改动记为未证明，工程测试不能记成自然运行。准入路径走到不代表委托/成交
或最终会计成功，原结果和原通知 claim 不变；派生审计失败只在本地降级。

## 已采纳的依据与边界

2026-10-22 的完整比较截止 10-21。57 组同进场已平仓 A/B 配对，在统一资金回放中
A 为 +11.4389%、B 为 +19.0082%；完成样本偏差仍在，支持保留 B 退出而非宣称最优。
48 个具备严格 D+1 证据的共同信号日，E / M 资金路径为 +14.1879% / +11.9634%；
扩大到退出日期未证明的旧标签会翻转排序，因此 APP 保留 E 和普通 COLD 默认门。
共同成交路径的差异同时涉及买价和退出日期，不能只看单笔均值或把差额当可追回利润。

APP 继续现有 E、B 分阶段退出、动态资金、10%/20% 损失预算和原单纪律。
M、open 限价、no-KOL 只占三个独立研究槽；这次工程升级没有晋级这些策略。

## 从原始批次到实际结果

| 阶段 | 职责 | 完成证据 |
|---|---|---|
| morning producer | 完整原候选、模式事实、不可变批次 | 日期、原 checkpoint、raw/canonical hash、策略 SHA |
| KOL writer 与当下判断 | 唯一来源语义；当前适用性及独立复核 | 原请求、精确映射、有效 policy |
| 共同裁决 | 解释原门与 KOL 效应 | `book-b-adjudication.v1` 每只候选的原因 |
| 最终计划 | 共同整手分配与政策上限 | `book-b-final-plan.v1` 资金事实、候选、计划经济字段 |
| APP 执行 | 账户/行情/原单门，串行提交、准确终态 | intent、claim、柜台号、成交增量、未决状态 |
| 会计与研究 | lot、费用、资金流、同频估值、分歧 | 原账链和独立资金账户，实际与模型结果分栏 |

`book_b_workflow` 解释策略，`book_b_allocation.allocate_policy_rows` 负责同一分配规则。
`compare_final_plans` 首先比较来源，再比较规则、政策/选择、资金输入、执行模型和最终
订单经济字段。日常报告会用原 owner 的 runs/history 中已验 hash 的 APP final_plan 与同日 app_b_control
逐一比较，并把首处分歧送入 weekly evidence。旧回执缺 final_plan 时记录缺证，不重建。
相同选择 hash 不能代替相同手数、成交或收益。APP 的 final_plan 是
归因证据，实际执行权限继续由原 guards 和 durable claim 决定。

原 Paper A/B/T 及 A 性能传感器保留历史和现行写者。原 Paper B 的较宽候选池作为旧流程
对照；新的 `app_b_control` 使用 APP 分配器。两者不能混称同一 Paper B 账户。

## 当前判断与“不动”的解释

有效中性政策、复用有效政策、当前请求已完成、支持超时/缺失/风险免等分别记录。
当前请求完成要求 decision/review 同时绑定原 `morning_request_sha256`，且原预算内
完成。`mode_mappings` 保存原词、精确目标、exact/conditional/unmapped、条件和当前
适用性，独立审核绑定 `mode_mapping_reviewed`。普通 COLD 不因关键词或模式别名解除；
合法 v2 模式跟随仍只消费原有授权接口，UNKNOWN 不恢复。

候选被选中后，政策缩放、账户风险、已有持仓/预留、整手、行情和订单门仍可能拒绝。
没有 final_plan 的旧回执保持未证明；不补写过去的决策或重放已完成交易日。

## APP 买入权限与顺位补位

当前 primary APP 新 BUY 按 Contract §4 的科创板权限过滤：跳过 688/689 后，在原冻结
候选顺序中检查后续合格候选，保持原席位数上限、每模式一只及所有策略/资金/风险门。
普通 COLD 不成为替补；有效的精确 KOL 模式跟随仍由原接口验证。过滤、跳过原因与最终
名单写入 `app_buy_permissions` 和最终计划；共同策略指纹保留过滤前含义。
旧 intent/UNKNOWN 只沿原单对账，SELL 保持原路径。

已有 authority=0 前向账户按登记协议继续，不套用当前 APP 账户的权限限制；其共同裁决
显式 `app_buy_permissions.profile=not_applied`。`compare_final_plans` 在共同策略后、资金
分配前比较账户权限，保留此项实验归因。Paper A/B/T 原选择及历史保持。

## SELL 闭环

非 EOD 的原保护性 SELL checkpoint 延后前日 BUY/SELL 历史读取；稀疏首 poll 与
APP runner 都消费同一 canonical 意图族和完整原事件链分类，保留旧 claim/状态。
为什么两处都要接：只修 APP 内部，poll 的全局旧单门仍会使其不可达。该分类仅允许
进入当前自有 lot/可卖量核验，不释放现金、推断旧单终态或允许新 BUY。同日 BUY、
坏来源/日期/账户、当前数量和 T+1 等门继续生效，EOD 仍核验全部原单。
单个 lot 缺少原策略冻结时，只延期该 lot 的策略判断并在本地记录原因；其他已独立证明
来源的 lot 继续。财务持仓和风险敞口仍包含全部已证成交，不用缺失上下文制造新退出规则。

完整账户读失败，只对已分类的只读证据错误尝试独立 `sellable_only`：同账户/同日/
60 秒内、完整结构及关键格置信度、自有成交链、当前数量/可卖数量、lot 与 T+1。
身份或日期不符保持阻断。投影不提供现金、估值、NAV 或结算；BUY/EOD 继续原完整门。
提交前再次检查当前可卖数量、全部当日委托 ID 和目标 tuple，原意图、报价、双钥匙及
claim 保持。资金读取失败不会冒充“已核验资金”。

原 intraday checkpoint 在原 120 秒总预算与 14:57 较早截止内，完成串行交接后调用
`reconcile_existing` 读取已 claim 的原单，等待期间释放 APP/账户锁。预算在 APP 准备前
持久化；不因回读重置。ACK/PARTIAL/UNKNOWN 是 pending；已成交/撤销/拒绝才有对应
终态。进度文件和最终回执分别保存。后续 lot 失败也须保留此前订单，禁止用第二个 runner
重报。截止未证明保留原单、部分成交和 UNKNOWN；正式结算仍严格。

`app_lifecycle.json` 将原 freeze 引用、计划、报价、限价、柜台号、fill、lot、资金与
费用观测连起来。时长标作本地观察时长，不冒称交易所撮合延迟。明确 user-assisted lot
单列；有自动执行链也不据此排除未记录的人工帮助。最终费用或现金归属不完整时，
确认利润为未知，估费收益另列。

## 独立前向资金实验

预登记协议 `app-b-forward-funded-v1` 及机器定义 `book_b_forward.PROTOCOL` 固定一个
10 万元基准和三个同资金、费用、风险、B 退出的挑战：

| 账户 | 唯一挑战 |
|---|---|
| app_b_control | APP E 筛选、共同分配和当前 live policy 的控制组 |
| mode_m | 显式 mode_star 参与度；继续当前模式资格、COLD/UNKNOWN 门 |
| open_limit | 数量保持共同分配，限价改为 min(open,basket)，检验价格与未成交成本 |
| no_kol | 关闭当前 KOL 增量，保留其余确定性门 |

全部状态在 `output/research/app_b_forward/`，一个锁内原子提交四账户状态及来源事件。
首次未来原始 morning 才建立计划；重复同日调用只读已消费结果，过迟输入记录不回填。
独立账户始终不调用 APP，不修改 canonical paper，不获取新的交易权限。

研究在原业务完成后运行，因此与 APP 的开盘执行时刻可能不同。该时序差异在协议、计划
和收益报告中明示；这不是同一时刻可实现收益的证明。每个模型订单登记实际创建时钟后，
才使用下一个完整五分钟窗口。只有完整分钟覆盖、时间/代码绑定、价格及成交量单位可核验
才模拟撮合：达到限价且最多使用窗口内满足价格条件成交量的 1%，按限价计费成交；剩余
数量仅在模型内到期。未知窗口保留资金/数量预留，不填入确定成交或确定净值。
这些是事先固定的模型假设，不能推断 APP 会成交、会部分成交或会自动撤单。

限价挑战同时保留全部计划、pending、零成交、未知、部分成交、费用、持仓和资本占用。
未决数为 pending + unknown；缺少 morning 的交易日与缺少 EOD 的交易日分别显示。净值使用
当前可核验价格；同日正式收盘价可用于 EOD。缺日保持缺日，观察点回撤不称完整日频回撤。
KOL 到期按真实消费时点降级；原计划与来源字节保留，不能用后来的政策重写前一计划。
行情按共同裁决后的四组候选并集获取，包含合法模式跟随新增的冻结候选；采集期间政策变更或到期必须明确拒绝这次未覆盖采样。研究事件使用原 supervisor 固定的源码版本，部署目录后续更新不能改写版本归因。

报告时点与已证日历截止分开。已有日历证明的日期按本次报告时点检查缺 morning/EOD；最后日历观测之后的尾段标为未证明，不因刷新报告时间就声称覆盖完整，也不凭周几补出交易日。

## 原任务的运行顺序

- morning execution：原 B/T 业务都结束后，shell 调 `research_book_b_forward.py --phase morning`。
- 14:25 与 14:45：原启动器在 paper/APP 都返回后调 `--phase monitor --checkpoint-phase precheck|closing`。普通 opening/sparse
  原 owner 在其两端业务完成后携带原 `--checkpoint-phase opening|sparse` 调用一次。晚到不改变阶段；仅 closing 允许软退出。无 tick 权限或控制层 no-op 的任务不运行研究分支，已完成的合法业务 no_action 仍推进独立模型账户。
- EOD：原 paper shell、APP EOD 和 statement 均结束后，由同一个 EOD owner 调用 `--phase eod` 一次，同时推进模型并刷新报告；研究采样不排在 APP 对账之前。
- weekly：原 shell 先刷新 report，weekly evidence 固定协议、资金报告、APP 生命周期的精确字节。

独立研究失败只标研究降级，保留原业务退出码；不延迟原 SELL 交接，不把研究 ready 当业务完成。
研究订单后续通过原登记窗口核验，不能靠重复 canonical paper_record 获取另一策略的成交。

## 维护、晋级与验收

每周沿三个固定 experiment_id 跟踪继续、反证、修订或退役，先处理既有实验再新增。
完整费用后资金收益是目标，同时看回撤、资金利用、尾部损失、未成交与未知分母。
APP 撮合规律仍须实际原单和 contemporaneous quote 验证，不能从模型或六组样本推断。

有收益结论前须核对完整机会日期、点时、资金约束、费用、样本外和成本敏感性。
`research_run.py` 的逐笔护栏与完整资金账户证据各自满足；组合日收益不能冒充逐笔样本。
永久晋级继续 §10 人工门，不由周报或累计收益排名自动启用。

工程验收区分代码/离线隔离测试、真实 APP 只读端口验证、未来原单自然终态、未来资金收益。
后两项不能由测试或说明替代。回滚定向 revert 源码 commit，保留原订单、协议、输入、研究
账户和会计历史；已有模型账户协议不兼容时拒绝继续，另行登记新实验而非覆盖旧状态。

## 晨间 KOL 准备与生效链

按 Operating Contract §1d 和 [准备操作](../.codex/skills/xiaocao-trading/references/kol-opening-preparation.md)，
APP/Paper分别在原owner下完成一次全观点条件准备；冻结后只复核相关结论、全部变化和当前
账户事实。准备authority=0，正式source/独立复核/发布及COLD默认门保持。
回执分别记录准备接受、无变化时草案装配或实际最终dispatch、增量、正式政策及原consumer采用；模式/仓位
影响须能追溯到来源、条件和当时事实。准备完成不算决策采用，也不能证明收益提升。

用户 2026-11-02 授权的模式/赛道/候选偏好使用 v3，绑定原请求完整 freeze；
APP/Paper 共用 `kol_policy.select_book_b`，其纯选择器只重排原 ACTIVE/PROVISIONAL 合格池，
原小草显式 COLD 例外及所有账户/行情门继续。APP 权限补位重新应用相同偏好，Paper
整手 reserve 顺序保留相同候选优先级。选择回执与最终手数/成交分别记录。
daily morning 先提交 baseline，再用已接受准备生成独立推荐预览；pipeline 区分
推荐预览、正式策略采用、账户分配及实际成交，不把相同代码冒称相同政策或收益。

离线验证：`PYTHONPATH=src .venv/bin/python scripts/kol_selection_replay.py
--bundle-root output/live/morning_bundles --output-dir output/research/kol-selection-replay`。
它验证原不可变数据、选择不变量及读取/校验/选择/渲染/落盘 p50/p95；人工构造偏好
仅测试排序机制，可选 authority0 `--analysis` 只按其原交易日重放。语义模型与远端
核验时延单独计量。缺当时政策或完成持有期、费用、成交分母时，收益效果保持未证实。
加 `--raw-strategy --date <YYYY-MM-DD>` 可从该批次每份原始 normalized API 响应的
路径/hash重跑真实策略与基线排序；模式资格、K/P 分数及价格事实仍使用该批次原记录，
不重训盘前模型、不把后续行情回填到旧策略。原 source/date/code 调用顺序须完整匹配；
旧批次若未归档响应文件就拒绝该 raw 回放，不能改用当前数据冒称原始输入。
当已另行批准无可执行增量时的提前 deferred，保留所有未知条件但不花开盘时间等待模型；
这与待审核草案、正式中性政策及实际采用是独立结果。

## Paper B opening cost coverage from 2026-11-30

The original Paper supervisor requests the complete set of eligible priority securities plus its eight ranked reserves. The opening quote request is shared. When a symbol needs its own trade witness or minute-price check, selected names go first. The v2 capture binds the exact requested lists to the original selection and source observations. The locked writer rechecks the current judgment, valid entry and first-minute HIGH evidence. It uses the full priced shortlist in original candidate order when allocating board lots under the existing cash, exposure and per-mode limits.

The weekly review separates extra shares in an originally selected holding from a trade in a replacement. A missing pre-risk seat, an unproved price, and a zero-share final approval have different consequences for this comparison.

用户另行明确授权的独立小仓位探索不重开已终结晨间批次。已成交实验可通过
`experimental_monitor_contexts` 仅接入现有 v5 退出上下文：核验原 canonical intent、
原 decision 的 allocation proof/hash、精确全成柜台回执和当前自有数量。该回执
不授予新买、KOL 政策或永久参数权限；不修改原计划、成交或晨间 freeze。缺证
仍为 strategy_source_unproven，T+1、当前 APP 可卖量、行情和原退出窗口保持。

盘前 `kol_source_coverage` 单独披露小草已登记最新报告、排除原因及当前合格
短线观点数。投影质量通过仅表示记录有效，不表示存在可用的小草当前判断；
缺失不能由其他作者的内部覆盖率掩盖，也不改变独立基线或订单安全门。
既有 entry-clock 研究 owner 的自然池观察保存完整低吸成员的指标与时间、
原响应/hash和读取缺口，不按 COLD 或原规则命中池裁剪。它保持 authority=0，
只为当前适用性和独立试验准备提供证据，旧回执不重放，不授予新买或政策权限。
