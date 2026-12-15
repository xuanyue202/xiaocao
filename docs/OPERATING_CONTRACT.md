# 小草运营契约（Operating Contract, SSOT）

**版本**：4.67
**状态**：现行
**适用范围**：所有 paper / 未来 real 的实盘环（live_recommend → paper_record → live_monitor → eod）与回测
**关联实现**：`src/xiaocao/live/{safety,capital_keychain,foundersc_native_ax,foundersc_native_broker,trading_execution,book_b_live_lifecycle,book_b_live_intraday}.py`、`src/xiaocao/live/intelligence_policy.py`、`src/xiaocao/kol/{morning_snapshot,intraday_morning_input,intraday_morning_observation}.py`、`src/xiaocao/strategy/{mode_switch,trend_rules,kol_reference}.py`、`native/foundersc_ax_executor/`、`kronos_screen/scripts/{capture_signals,forward_eval,paper_record,settle_book_a,settle_book_t,decompose_pnl,quality_governor}.py`、`scripts/{book_b_live_morning,book_b_live_intraday,live_monitor,research_mode_switch_replay}.py`
**回归测试**：`tests/test_operating_contract.py`
**借鉴**：QuantDinger `docs/SIGNAL_EXECUTION_STANDARD_CN.md`（契约 SSOT 结构）+ `docs/agent/MCP_SETUP.md`（paper-only 默认 / 双钥匙 live gate）

> 本文件是**单一真源（SSOT）**。`xiaocao-trading` skill 与各 automation **引用**本契约，不重复其中的口径。任何口径变更 **MUST** 同步本文件版本号与第 12 节修订记录。

---

## 1. 目的

实盘环由多个**全新上下文的 agent**（5 个 Codex cron）轮流操作。若口径不统一，会重演 iteration-7 的教训：book A（验证口径）与 book B（实盘 stop 口径）漂移（曾 -4,191）。本契约把"agent 写什么、确定性脊柱如何执行、回测与实盘如何对齐、资金动作如何被守门"固化为不可变法律。

---

### 1a. 当前实验环境与执行标准（2026-09-12 用户说明）

当前部署用于股票交易研究，分为两层：

| 层级 | 执行与成交事实来源 | 用途 |
|------|--------------------|------|
| 本地数字模拟 | 本地确定性成交模型与 paper 账本 | 策略回放、纸面成交和对照研究 |
| APP 服务端仿真 | APP 连接的黑盒仿真服务；以其委托、成交、持仓和资金回执为准 | 原生 AX 端到端交易流程实验 |

用户明确说明：当前 APP 服务端仿真无法影响真实券商账户。此说明针对当前
研究部署，不外推到其他 APP、账户或未来服务连接。沿用的 `live`、`native-app`、
“实盘”和 `real_capital` 等代码/历史名称不单独证明后端资金性质；适配器固定返回的
`environment=live` / `environment_proof_complete=true` 也不是服务端环境鉴别。
本节记录用户提供的环境背景，不声称代码已经独立验证后端，也不通过改名关闭既有运行门。

两层均按正式交易纪律运行：保持当前策略与仓位、交易时段、报价时效、费用、
T+1、流动性、账户隔离和精确一次规则。知晓仿真不改变候选选择或执行积极性，
不以“模拟”为由放宽交易条件、随意试单、补造成交或重置亏损。APP 仿真成交
只能来自服务回执，不能用本地理论成交替代；两层账本及实验结果分别保留。
旧文中的“不读取模拟成交”指 APP 路由不读取本地 paper 成交，并非否定服务端仿真。

故障恢复优先使用 Python 原子能力和项目执行端口。模型多模态接手用于在
交易窗口内定位并通过真正的前置依赖；若端口故障而必须直接操作 APP，
沿用已冻结计划、账户、代码、价格和数量边界，记录可绑定原计划的操作、
柜台订单、成交与持仓回读。无法绑定时先修复必要端口或证据环节。恢复分成
**窗口内必要修复 → 最小验证与合法交易 → 终态/未决回读 → 盘后根因修复、
5 Why 与必要回归**。
具体步骤以交易 skill 的 `references/book-b-live-repair.md` 为准。完整测试、
长篇假设分析、复盘和 commit/push 不占用紧急恢复前的交易窗口；会影响当前
订单正确性的检查必须先完成。提交是否可重放由 durable claim、精确柜台
回读及可见副作用判定；未知的同一委托不盲重放。新交易日独立的自有持仓
退出按第 4 节当前 APP 可卖事实重新判断，旧委托身份与未决状态继续保留。

验证按能发现的实际错误选择：保留订单、金额、成交、重复副作用、会计及部署
连接检查；删除仅锁定文案、版本号、模型偏好、篇幅或实现写法的断言。文档改动
检查差异、链接与配置即可，不要求交易测试全套通过。事后回归也只覆盖受影响
行为，新的失败或未解决疑点才扩大范围；复盘记录原因、修复和验证，不凑假设
数量或固定问答格式。测试通过数量不等于交易已完成。

### 1b. Book B 早盘紧急执行优先（2026-09-12 最新决定）

09:25–09:30 冻结选股与 BUY 收单，以及各自合法窗口内的保护性 SELL，
是优先恢复的不可补交易机会。先运行正常完整读取；某支持/对账步骤失败时，
立即判断它是否为该笔交易的真实前置依赖。非前置依赖记缺口并继续；前置
依赖先做限时、无副作用的 Python 读取/恢复，仍失败由模型用多模态检查并
恢复所需原子能力。只读、导航和提交前动作可有界重试；委托提交按 durable
claim 与精确副作用证据判断是否可重放。完整复盘和充分回归放在盘后。

方正 APP 工程模拟测试（自动化专项回归、端到端试单和手动压力测试）只在北京时间周六日或工作日 09:00 前、11:30（含）–13:00（不含）、15:00 起运行；工作日 09:00–11:30、13:00–15:00 禁止。入口及等待锁后均须检查，不能借正式交易入口绕过；未结试单保留原回执并在允许时段恢复。正式交易及必要的生产故障修复按下述原流程执行。实施细则见 `docs/FOUNDER_NATIVE_AX.md` 测试时段说明。

晨间任务先调用小草 `/stock/trade_cal`，核验今日是否交易日；最近交易日不同于今日则直接 `NON_TRADING_DAY` 结束，不进入 APP/KOL 预检、冻结等待、历史对账或企微交易告警。日历缺失或失败停在 APP 前，不以工作日调度推断交易日。

调度只负责预唤醒：APP 08:53、推荐与纸面 09:10（先做日历核验，纸面复用共享 KOL 准备）；脚本以北京时间绝对门等待，APP 09:00 才开始预检，推荐和纸面 09:25:01 才消费集合竞价数据。推荐所需来源、排序覆盖及全部 active 定价未就绪时每2秒重试原调用，不按超时丢弃候选或把缺数据记作 NONE。09:00立即启动一次原APP进程（默认冻结等待2100秒）并行检查行情认证、会话及来源准备；初次确认APP就绪后静默等待至09:24，此前不重复APP保活或冻结文件轮询；09:24恢复会话检查及必要解锁，再恢复30秒心跳，09:24:50起主动等待09:25冻结。等待分段校时并受原超时约束；晚启动立即检查，不额外等待。行情预检只证明接口可达/认证，不证明来源齐全。

**2026-10-19 用户批准的证券范围解析**：当天推荐先通过成功、非空且结构有效的专有
`stock_info` 新鲜读取解析原始股票池/方向名单。目录之外的代码自动剔除，保留原名单
hash、目录 hash/观察时间、剔除代码及 `NOT_IN_SECURITY_DIRECTORY` 原因；它们不进入
有效候选及指标完整性要求，不因单只目录外代码堵塞整批。目录为空、失败或损坏时
不能据此批量剔除；目录内代码缺指标、来源或 active 定价仍沿原进程等待。当前目录
只用于当天推荐，历史研究不得用它造成幸存者筛选。全部必需来源已完整证明后，可
在原观察时间起最多60秒内复用同一版本和新鲜价格完成冻结；超期重新校验完整来源，
不要求连续竞价中正常变化的数据反复逐字相同。未执行价格检查时数量记未知；真实
缺口立即通过原 supervisor 事件报告具体来源和代码，保持原进程、冻结与交易权限。

来源时效统一从原 `observed_at` 起算，包含网络耗时；单股价格也保留各自观察时间。正式 capture 在发布锁内、首份不可变 checkpoint 落盘前核验完整来源与全部价格，超期回原进程重新采集；已经提交的原批次仅做精确字节恢复。09:25–09:30 的交易所报价时间规则独立保留。原始目录响应以内容寻址文件/hash 和请求时间保存，同时保留归一化 hash；纯缺价也产生去重的精确依赖事件及首次/最近观察证据。

原生产者未提交阶段可通过同 owner/Automation/Thread/run/行为哈希绑定的 `morning_source_recovery.py --request` 唯一 claim 请求原进程清缓存重检；不启动进程、不注入代码、不重置原预算。已终态、已提交、过期、身份/运行版本不符拒绝该入口。原本无限等待的生产者保留其无限等待语义，不能据此延长消费者原截止。`morning_pipeline_status.py` 只聚合各 owner、版本绑定的支持截止、原 APP deadline、依赖和实际消费者回执；上游 ready 不能替代下游成交或终态。缺证据保持未证明。

纸面 B 的冻结等待与 T 独立流程在同一监督器内并行；T 的成交窗口等待位于共享账本锁外，正式写入仍在锁内重载/恢复并串行。T 控制写者在锁内归档不可变账户/持仓/成交快照；T v2 绑定这些精确字节与控制回执，失败的 T 不运行影子消费。报告更正重用旧观点时，完整终态发布 manifest、共同 publication identity、逐条观点/评价及关系来源绑定共同证明版本沿袭，保留原始语义版本，不改写为报告新版本。T 适配器按已证明的服务端回执时间选择每份报告完整终态 head，维护历史不重复计入观点；同时冲突 head/不完整清单继续阻断。使用实际来源观察时间，保留原观点评价/有效期时钟。关系明确引用的历史目标只按精确终态清单补齐，并标为 reference-only，不能重新成为当前支持。本地缺失的既有发布可通过梁慧精确只读 report/current manifest 与全部 immutable 记录回读补内容寻址缓存，校验真实 observed_at、完整记录/hash 和 published 状态；这是来源镜像，只入历史索引、不提升为当前输入；只补当前关系的直接历史目标、不递归引入其旧关系；不 stage/重发/更正语义。开盘前预载日历和历史模式证据，记录真实阶段耗时；支持预算不足按原门降级，不延长时效或回填迟到判断。

原进程的 APP/helper 预检或冻结前保活依赖失败时，先持久化 `dependency_recovery_wait` 请求、真实任务身份和脱敏失败证据，保留原调用栈等待修复。可自动修复的问题只记本地；明确需要用户完成的认证/授权才即时通知。请求所属任务修复后通过 `morning_preflight_recovery.py --request <精确路径>` 请求一次重新核验；信号本身不证明 ready。09:24 还有一次自动边界核验。helper 明确证明密码和确认动作均未发生、无用户操作缺口的 `not_attempted` 依赖可每2秒重新核验；已确认或不确定密码动作仍保持跨进程保护。依赖恢复与冻结等待共用启动时的2100秒总预算，不因信号或失败重置；不可修复的凭据/授权缺口、预算耗尽或经济/策略门仍产生真实终态。Python 运行时修复不假定已被原进程热加载；原生 helper 可在重新核验时采用新源码哈希构建。

密码动作先持久化账户绑定的尝试 claim，再执行唯一动作；未获证明或中断的尝试跨进程保持禁止自动再试，只有精确账户就绪回读解除该保护。解锁前可关闭账户匹配的已知“消息中心/交易已重新登录成功”通知；也可关闭本次密码和确认动作均未发生、文本/控件/主窗口几何唯一匹配的陈旧密码错误 sheet。须证明弹窗消失并重新绑定同一账户、进程及解锁控件；明确失败或不确定的旧密码尝试不因此解除，未知弹窗保持受阻。解锁尝试终止不等于整个晨间任务自动终止。2026-10-01 用户通知偏好：启动、ready 和可恢复问题只记本地；企微以一条合并结果说明交易结果、原因及是否需要用户处理，单笔异常并入结果，未变化的同日恢复不重发。09:30仍未确认时可通知一次，终态变化后再报。明确用户操作请求及时通知；发送的通知保留精确配送证明，不能声称用户已读。

每次原生操作批次开头先通过账户绑定端口检查对话框，每笔填单前再次检查；仅处理已知且账户匹配的登录成功通知，或上述精确证明的密码动作前陈旧错误 sheet。macOS 标题栏控制辅助窗口须有精确控件及主窗口几何证据，不能仅按窗口数量判断弹窗。helper 明确证明 `attempted=false` 且 `confirm_pressed=false` 的密码动作前失败记为 `not_attempted`，修复本地依赖后沿原任务重新核验；缺失证据、中断或可能确认仍跨进程禁止重放。不得仅凭失败状态名称推断未操作。

**2026-10-21 用户通知修订**：晨间企微和日常 Codex 摘要展示本次委托/成交、实际执行受阻原因及明确需要用户完成的动作。常规历史未决委托、历史证据读取缺口及其数量留在本地对账工件，由原任务在黄金窗口后负责核对，不逐次推送或包装为用户待办。历史问题若实际阻断本次执行，仍说明本次受阻原因；只有具体凭据、权限或外部材料确需用户提供时才提出明确请求。原订单状态、claim、会计与精确一次门继续保留；已送达或送达不明的通知不因文案升级重发。

09:00是故障恢复余量，不是策略选股时点：行情使用`market_data_preflight.py --scope authentication`的一次认证读取，不要求当天尚未发布的核心指标；来源检查用`--history-fresh-through <today>T11:30:00+08:00`补验即将在开盘窗口失效的历史清单，保持24小时有效期及真实as-of不变。完成后sleep，不重复完整分析；09:22核验最新来源增量；来源就绪后立即预热 Sol 判断与独立主审，不能等到冻结才启动语义分析。冻结后以同一次请求提供当前账户、风险回执、候选及行情适用条件，预算从完整输入就绪开始。09:24之前允许APP自然锁定，09:24通过既有会话恢复流程重新确认；恢复失败沿原失败路径处理。09:24之后的保活仍有AX查询和必要解锁成本，提交窗口及执行前的新鲜账户/行情门保持不变。

remote writer 对新报告只做一次完整语义工作：同一经校验的 semantic bundle 原子发布灰常亮报告、`viewpoint`、初始 `viewpoint_evaluation`，后续维护只追加当前性评估与观点关系。LiangHui 的这些记录是交易消费者唯一的来源语义 SSOT；不得再派生 `kol-source-preparation` 笔记或逐对象来源语义包；§1d 的晨间条件准备只消费这些已发布语义，不能成为新的来源 SSOT。每条可能影响 Book B 判断的观点应在 writer 端保留期限、触发、证伪、不确定性、证据及显式当前性。缺失这些字段是 writer 质量降级，不由交易任务重读正文补做。

09:00、09:25和稀疏盘中任务只构建无报告正文的 hash-bound 紧凑投影。进入模型正文的不是全部 `current/uncertain`，而是最新 `current` evaluation 已显式标注 `book_b_short_term`、仍在 `valid_until` 内且具备 triggers/falsifiers/uncertainties 的短线子集；`uncertain`、未分类、非短线或条件不完整的观点只计数，不进入正文。投影原子写入后，下游用其 `path/hash/counts` 做一次有界 runtime 当前适用性判断，并结合各自冻结候选、账户、风险和实时事实；正式决策发布时只为被引用观点精确加载对应报告并完成现有远端验证。投影缺失或质量降级时回确定性基线。它本身 `authority=0`，不能预认开盘条件、扩大资本权限或替代§2a正式判断与独立复核。

**09:25–09:30优先完成当前交易流程。** 遇到AX代码故障，立即定位最小失败点、修补、做必要验证并通过原计划恢复入口继续；缺KOL材料，优先复用本地完整阅读文件，按准确report_id补读缺失来源。主审在语义分析任务运行时同步独立阅读，不等草稿到达才开始。必要信息与订单正确性仍须证明；完整回归、打包、Git和复盘放在当前流程终态之后。

撤回09:28:30定时提醒、倒计时播报和09:30准备未完成自动跳过。用户2026-09-16确认APP在09:25后可以排队收单：BUY最早提交改为09:25，整批理想09:28前、最迟09:30前完成柜台收单证明。09:30是提交时效要求，超时必须记录为延误，不能报告达标；出现非预期情况时持续紧急修复，不凭到点放弃。后续是否可执行由原策略、行情、连续竞价时段和原计划recovery_deadline决定。既有未终结intent中的opening_preparation_deadline是撤回的历史元数据，不再作为失效依据；已经终结的计划不会因此复活。

正式恢复用`--resume-plan-id`和`--recovery-action resume|reconcile|close`，不重跑生产器或修改计划经济字段。已提交/未知副作用只对账，未提交计划可恢复或正式关闭，真正到期的无claim计划仍可关闭。保留失败进度、各阶段时间和恢复历史，用于事后定位耗时，不再围绕时钟增加交易门。

原进程已在 preflight 或只读 review_account 终止且没有计划、准备或执行回执时，同日原任务可用
`--resume-preflight-receipt <原 runs/history 回执>` 接回原生产者批次。入口绑定
原归档、状态目录、日期与任务身份，在原生动作前持久化唯一续跑 claim；继续
原回执的准备预算和绝对截止时点，不重新计时或退还初始化耗时。续跑产生的 recovery_of 回执不能再次作为来源；原 claim 只允许一次续跑。旧回执缺
这些字段时必须显式提供已证明的原预算与绝对截止时点。
已有 BUY intent 或 completed/no_action 终态禁止该入口，改用原计划恢复。
精确且新鲜的旧 SELL 零成交证明可复用，原 UNKNOWN 状态与同代码 BUY 禁止保持。

盘中监控在账户锁内核验完整意图/事件链后，可将尚无claim、订单、成交或不确定副作用的BUY保留给原任务，并在回执`deferred_buy_plan_ids`中列明；它不阻塞已有持仓监控和原策略授权退出。账户与状态读取后重新核验；未结SELL及可能副作用仍先对账。该例外不释放BUY资金预留、不代替原任务恢复，也不绕过最终结算的未结计划检查。AX清空采用短间隔可读空值确认，等待预算400–900毫秒、含AX调用的轮询预算3秒；解锁就绪轮询也缩为3秒，就绪即返回，不增加长时间稳定空值等待。

来源的日期、观察时点、行数、hash、缺失/空响应和有界确认窗口继续保留；不把稳定结果冒充数据齐全。remote writer 的语义输入仍完整读取正文；交易消费者的 `projection` 只含已发布观点、评估、关系、必要历史端点与覆盖质量，不含正文。正式决策发布仍绑定当前完整context/hash，并仅对被引用报告精确补读和远端验证，不以投影代替来源证明。

**2026-10-12 用户明确修订旧 SELL 依赖**：当前 APP 动态资金政策的晨间独立 BUY，以新鲜账户绑定的可用资金、当前已证明自有 lot 标记和原分配/风险/行情/订单门推进。前日 SELL 的历史零成交或终态查询不再是其他代码新 BUY 的前置依赖，晨间在回执列出 `deferred_prior_day_sell_plan_ids`；原任务在本批终态后精确回读，EOD 仍核验全部未终态计划。旧 SELL 始终保留 UNKNOWN/reconcile_only、原 claim 和订单身份；同代码新 BUY 在 intent 绑定前禁止。当前 BUY、同日 SELL、不明意图及不确定资金预留仍阻断，禁止以可用资金为由重放旧单、扩大授权、解除实际风险暂停或伪造结算。

2026-10-29 晨间机制修复：原生事故因晨间汇总而延迟时，其投递状态为
`consolidated_only` 本地审计，不进入事后通用重试；已投递或不确定声明不重发。
同一 submit claim 的 UNKNOWN 内部读回错误变化不重复报警；新用户必需依赖或
真实订单/成交状态变化分别保留。通知写普通中文，技术证据留在本地。
稀疏监控遇 APP 当前未决单时，APP/KOL/research 仍受原 fence 约束；原 task 可在
精确初始 scheduler 身份和日期通过、同一 checkpoint durable claim 成功后，脚本
自动执行独立 Paper B 一次。它不产生 tick ACK、不接管 APP，也不消费 KOL 变化；
claimed/unproved 从不按时间清除。实际 Paper/APP 覆盖必须分开报告。

### 1c. 开盘准备与上下文预算（2026-09-17）

**原批次交接（2026-09-30）**：09:25:01 唯一生产者在当前 capture 的序列化回调中
先提交 `morning_bundle_commit_<date>.json` 引用的完整不可变 checkpoint，再发布
不可变 snapshot/执行 manifest/机器报告，最后原子发布 ready。checkpoint 保存
当前批次原始字节、日期、run、策略 SHA、canonical/raw SHA/count、真实生产者
Automation/Thread ID 和来源覆盖状态；捕获失败或空响应未证明不能生成真正 NONE。
缓存否决富化须另外保存 capture 原始字节/hash，并证明资格、顺序、行情和经济
字段不变。checkpoint 已写而 commit 尚未写的中断产生原 owner 修复请求；只有
精确匹配原生产者运行身份的恢复命令可从该原件完成提交，消费者不能补签。
同 ID 的不同 Thread 不可重新发布既有批次。平台尚未提供可信 scheduler run token，
环境身份与文件 hash 不构成调度器身份认证，此缺口须明确报告。

APP 与正式纸面消费者通过共享 `morning_bundle` 验证相同批次，使用前回查原
checkpoint 并固定实际消费副本；正式纸面不回退可变 `signal_snapshots.jsonl`。
旧不可变交接须完整核验 date/run/strategy/hash/count/report/queue。
历史格式只适用于 2026-10-01 上线日期之前的原证据；上线日期起只接受原生产者
commit，不因三个旧式文件自洽而授予当天执行权。执行 manifest 逐项验证有序
代码、Book、模式和资格。活跃候选全部缺价是未证明捕获，不能发布零行 NONE。
临时读取或文件损坏产生精确 `morning_bundle_repair_required` 请求；单独文件锁和唯一 repair
claim 从原 checkpoint 恢复原字节到新的不可变副本，保留冲突原件。单轮锁等待
最多10秒；失败保留 request，由 owner 做必要代码修复并运行
`morning_bundle_recovery.py --request <exact-path>`。原件不可证明时暂停相关新增
风险，不重选、不改期望 hash、不重跑已经失败的生产者。恢复不重置原等待预算，
不改变 durable intent 或重放 terminal paper/no-buy/UNKNOWN。

执行包先于可选新闻和人类报告交付；它包含当前资格、行情字段及有效缓存否决。
后续情报按原 snapshot/checkpoint SHA 和完整代码身份写独立 support 证据，不能
改变候选或经济字段。显式 `intelligence-trade on` 必须消费已完成且验证通过的
同批次 support，保持新有效高风险 veto；缺失/损坏不能静默当成无否决。
空支持不能撤回原已证明的事件；合并后仍由现有类型和真实事件时效判定。
零行成功捕获不要求无用支持；shadow 缺失支持和缺失评审队列须明确降级，
保持基线，不能称为已完成评审。
默认 shadow、KOL §2a 来源与独立复核、当前账户/市场门继续按原权限执行。
后续 review queue 绑定原提交快照，富化共享研究行不产生第二份交易 freeze。
记录配置槽位、真实脚本入口、capture/commit 和消费者阶段时刻；拿不到的
scheduler dispatch/task-start 填 unavailable，不能由文件 mtime 推断。

2026-11-02 KOL 来源路径修复：交易判断正文上下文使用 `context --decision-sources`，
只为精确引用报告做当前回读；全体已登记作者、观点、评价及关系由完整且已验证的
writer 发布回执保留，不因无关历史缓存过期而全库远端补读，不宣称历史刚被远端验证。
准备封存前以 `context-check` 排除已知来源覆盖缺口。正式发布逐报告读取当前已发布
正文头与完整 manifest；内容、评价或关系 manifest 不变时复用已有精确哈希的不可变
记录，变化、缺记录或坏哈希仍拒绝旧判断。独立复核、当前适用性、原请求与截止、
COLD/UNKNOWN、资金及订单门保持。完整历史审计仍有独立原入口。

LiangHui 语义投影质量、来源读回时效、当前正式决策是三个独立状态。相同hash的已发布观点不会因为过了十分钟而重新提炼；历史TTL仍24小时，09:00补验应覆盖11:30恢复窗口，保持真实as-of并只按准确ID刷新。`projection`的ready/degraded只描述已登记纵向记录是否完整，不称为交易ready。

短线投影没有固定条数或 latest-N 上限：每条观点独立通过同一显式标准后即进入，最终数量是标准的结果。标准要求最新状态为 `current`、writer 明确标注 `book_b_short_term`、仍在 `valid_until` 内，并具备 triggers、falsifiers 与 uncertainties；utility、priority 和评估时间只用于稳定排序，不得改变集合成员。不得使用持仓、资产名或关键词代替语义分类。历史 evaluation 缺少分类时生成只含精确 viewpoint/evaluation ID 的 hash-bound backfill manifest，由 remote writer 逐对象追加评估；早盘不得打开该清单或全量观点自行补做。

09:20前原子保存紧凑投影的path/projection_sha256/source_fingerprint/counts和质量结论，并按§1d封存独立复核的条件准备；不重做来源语义。projection_sha256绑定含审计时点的单份文件，只有稳定source_fingerprint变化才表示来源语义变化。若已有足够事实可形成适用正式判断，可提前发布并按真实条件选择valid_until；不能续命、回填时间或强制中性。确需开盘事实的部分留待同一份投影的最终适配；09:25只核对source_fingerprint变化与当前条件。新/变更来源仍只由remote writer完整读取并独立复核。

完整request、候选、回执保存文件，stdout默认只给紧凑通知、路径、hash及实际deadline；brief保留候选的决策相关字段，其他细节按需从原件读取。09:20前保存恢复检查点（原进程ID、投影路径/hash、仍缺事实、下一动作），09:24起只按runner事件读取紧凑状态，禁止模型盲轮询。自动压缩时点由客户端决定；通过减少输入和提前checkpoint避免在开盘依赖满上下文。FILLED/CANCELLED与策略SKIPPED混合也是终态，UNKNOWN仍单独未决。延迟和支持层降级独立报告。

### 1d. 晨间分阶段预检与原订单等待（2026-10-14 用户批准）

原 owner 的本地 checklist 绑定 Automation、Thread、交易日、PID 和原绝对准备截止时点；
逐项记录状态、观测时间、有效期和证据。启动身份/日历、凭据、APP 账户与普通交易能力、
行情认证、企微信道配置、KOL 投影/输入加载、09:24 APP 复验、原冻结包、当前账户风险、
KOL 正式决策、委托成交以及事后会计/历史/通知分别可见。缺证保持 pending，过期显示 stale；
清单仅作审计，不替代任何执行门或把认证可达解释为开盘来源完整。初次 APP 检查复用
一个批次内原生就绪证明；每单前的账户/弹窗/报价/资金/授权证明仍须刷新。09:24 成功
回执单独保存，不能用 09:00 证据冒充。会话恢复先证普通同账户交易就绪，再 claim finish；
仅待导航的只读结果保留原 claim，绝不重放密码、Login 或 restart。

KOL 提前准备（2026-10-23 用户批准）在09:20前由§2a指定路由worker完整读取所有合格
已发布观点、评价、关系和规则一次，产出有来源原话、适用条件、失效条件及反证的仓位姿态、
模式关注和个股风险准备。每条观点映射到准备结论或有理由的背景/不适用处置；独立主审绑定
精确输入、实际dispatch、引用正文context和草稿hash后才封存，固定authority=0。提前准备
不是最终政策；“轻仓”不能机械造数，“重点看”不能自动恢复COLD，UNKNOWN及原资金门不变。

原冻结请求只组装相关准备结论、全局风险/反证、全部新增/改变/移除观点，以及当时冻结、
账户和风险事实；用分析者显式scope匹配，不按关键词/latest-N。评价变化使对应结论失效，
关系历史变化保守重审；规则变化或准备缺失/迟到则跳过新模型等待。原warm worker只复核
这些条件与变化，不对每笔订单重读完整旧投影。完整覆盖和来源证据仍保存在原准备回执。
盘前备好引用正文和输出结构；正式发布仍须当前来源核验、独立主审与原请求绑定。
2026-11-03 用户进一步批准：小草前一晚及近几天判断由独立来源 owner 提前综合，
APP、推荐及 Paper 共用，早盘仅判断当前是否适用。沿用远端 KOL writer 的既有 Automation，
早间唤醒提前至06:30，来源采集/写入保留07:30门；21:30及其他时段不变。取得原小时
所有权后立即检查已完整发布快照，准备 authority=0 的
`kol-opening-preparation.v2`；空队列仍静默，但这两个时段必须检查共享准备。
2026-11-11 用户要求修复准备连续过期：逐依赖判断，历史提醒送达未决只约束该提醒的
原 claim、对账与 ACK，不阻断对完整已发布来源的独立准备；保留其未决事实，禁止重发或
冒认送达。该例外仅限历史提醒；其他未完成或不确定副作用仍沿原受阻分支。hour_busy、来源发布未证明或投影质量缺失仍阻断准备。
2026-11-13 用户要求修复准备失约：耗时采集/分析不再全局阻塞独立的已发布快照准备。
来源 owner 收到 kol_shared_preparation_due 后立即启动此阶段，保留原采集进程/stdin；
只使用完整已发布 manifest，正在发布的半成品不进入输入。仍待采集/分析/发布的来源列入
coverage limits；新发布改变观点/评价/关系时使旧效果失效，由同一 owner 更新准备。
这些工作可并行，仍只有原 source/effect writer；不把准备当成第二轮抓取或语义发布。
准备不消费提醒、Book 或 ACK 状态作为来源真实性证明；来源门由原发布回执、完整
manifest、投影及引用核验独立证明。准备只消费已发布合格观点/评价/关系，完整覆盖不按 latest-N
或关键词筛选；小草判断按真实来源时点保留跨日延续、修订、冲突、条件、反证与缺源。
它不是第二套来源语义 SSOT，不把“可能修复”“轻仓”自动量化，也不制造明确模式跟随。
完整阅读、模式/赛道映射和引用预备放在行情到达前；盘中当前事实和未解条件保留。经来源与独立复核支持的短暂“先等开盘”
判断可提前形成0新增风险条件草案，绑定精确交易日、真实09:25–09:30竞价阶段并不晚于
09:30到期；早盘只核验显式条件再独立审核发布。后续承接/模式/账户条件保留为重评边界，
不能把“可不做”单句或“轻仓”机械改成禁买、数值缩放或永久新闸。
共享准备最长24小时，观点原有效期、新来源/评价/关系及规则变化另行约束，hash不变
不能续期。它不绑定 APP 登录/账户/交易完成，也不授予未来交易日权限。

每轮早晚来源 owner 在退出前分别记录原业务状态与准备状态：not_started、reused、
accepted 或 blocked，以及精确原因、输入/指纹、原观点到期、实际耗时与独立接受回执。
06:30 取得原小时后立即准备已发布快照，09:20前完成；21:30同时检查下个已证明交易日的准备，次晨仍验证来源与
原观点有效期。模型派发前以 --fresh-through <已证明交易日>T09:27:30+08:00 检查每条
原观点到期和最终草案期限；不能覆盖则立即保存 blocked 与具体 IDs，不花完整模型成本
再把它报为次晨就绪。可明确生成 source-only 准备，但它没有 morning-ready 证明。缺失、即将到期、规则或来源改变时由
来源 owner 当轮重新准备或修复具体依赖，不让早盘消费者补做、延时或延长旧有效期。

2026-11-13 用户进一步要求把盘前时间用于实际工作：新鲜06:30/21:30 source run 通过
--prepare-opening 在原 PID/Thread/stdin 内启动有界准备程序，先于 mailbox/采集。
已就绪输入5分钟内必须有实际指定模型派发证明，每个真实新输入最多30分钟综合、
15分钟独立主审、合计45分钟；原早间程序的最终准备截止09:20，晚间程序原预算60分钟。
初次来源/日历缺口明确受阻，不计准备完成；可修复输入故障不终止独立来源业务。
06时段的原 owner 只凭同 PID/Thread、原06 slot及07:30 release 回执进入原来源链路，
不开放一般06时段写权限。提前唤醒不提前采集，避免漏掉原07:30时点可见的新来源。
父级实际开启引用context的独立阅读，草案、独立审核与接受均绑定原阶段截止，完成后
才能封存带 preopen_program 的准备；唤醒、输入已加载或模型返回均不替代完成证明。
程序观察完整已发布来源变化及08:30/09:00/09:10检查点，即使来源业务先结束仍保留原
准备 owner 至09:20。未知 worker 保留原所有权；实际工具证明完成但未接受的旧输入
可释放真正变更的新阶段，未变输入、过期阶段不能续预算。源业务晚结束不延长准备截止。
准备通过、来源业务通过和正式政策采用分别报告；黄金窗口不补开综合/审核。
操作见[盘前准备程序](../.codex/skills/xiaocao-trading/references/kol-preopen-program.md)。

APP 和 Paper 以各自原 Automation/Thread/run 或 PID 生成不可变采用回执，绑定来源
owner、准备 hash、当前完整投影/规则/指纹和全部观点单元；不改写来源身份、不复用
另一账户政策。推荐直接读取同一产物作 authority=0 预览。缺失/过期/规则或来源变化
明确 deferred，保留独立有效政策和确定性基线；早盘不补派完整来源综合、不轮询来源
owner。现存 v1 APP/Paper 自有回执保留精确兼容读回。
2026-11-05 用户确认条件优先；2026-11-13 新请求绑定 `judgment_mode=conditional_first_v2`：盘前由来源
owner 与独立主审审核可执行条件语义；早盘只核验原冻结/账户/风险/阶段及候选有限谓词，
装配具体草案后由消费者父级立即独立复核，再正常核验当前来源、发布与消费。不再预载或
新派早盘 current worker；来源改变、条件不匹配、重要未解语义或缺证据立即明确 deferred。
条件接口不能表达的广度、私有分数、模式/赛道映射继续保留未知，不清空以制造可执行性。
不因偏好为空而声称中性判断完成。新路径支持总预算仍最多120秒，完成即返回；硬截止为
原请求预算、更早owner截止与当日09:27:30的最小值，发布/消费共同执行，迟到不补。
新 v2 保留09:20准备目标，并在采用回执明确 prepared_on_time / late_ready；
错过准备目标不单独否决仍在原支持预算内完成、来源有效且精确匹配的准备。
冻结时由原 prepare_inputs/checklist 再读取一次，不等待来源任务、不派新综合模型。
完整 eligible 观点、评价、关系历史相同而仅审计上下文/全库指纹变化时，可复用语义准备，
保留双方指纹、完整语义单元 hash 和当前独立来源核验；任何语义变化仍立即降级。
已有 conditional_first_v1 请求维持其09:20准备准入和原09:27:30/更早预算；
更早 legacy 请求保留原09:27及更早预算，不重算、不重放；旧worker仅供已绑定历史路径。
最终政策、独立复核、账户与订单门保留，不形成任务相互等待。操作见
[条件优先早盘](../.codex/skills/xiaocao-trading/references/kol-conditional-morning.md)。

APP和paper共用opening_preparation接口、各自保留owner与账户证据。操作见
[晨间KOL准备](../.codex/skills/xiaocao-trading/references/kol-opening-preparation.md)。

新早盘条件草案立即交父级独立复核，预算包含事实核验、引用核验、独立审核和发布，
保留版本绑定支持截止及09:28理想/09:30最迟收单目标，不延时或追认迟到草稿。准备通过、正式发布与
原consumer采用分别留证；超时不称完成中性判断，仅复用独立有效政策或明确回基线。
安全合格的基线BUY不受支持降级阻断；账户风险禁止BUY时不进入支持等待。

完整串行收单后释放批次 APP/账户 lease，原意图、预留和订单 claim 保留；原 owner 保持
awaiting_fill，09:30 前链条确定的排队 ACK 不反复查成交，09:30 后仅对已 claim 原计划
有界读回至终态或原绝对准备截止时点。只读端口拒绝无 submit claim 的计划，不填单、
补单、撤单或重报。正常 ACK/PARTIAL 不称为执行受阻；09:30 通知带已有精确委托事实，
稍后发送变化终态。截止仍未证明则保存精确 unresolved，明确原 owner 未取得终态且没有
已接受交接；不自动续预算、不推定成交/撤销，历史 UNKNOWN 和严格 EOD 继续约束。

---

### 1e. 当天交易优先与遗留问题隔离（2026-10-30 用户重申）

**业务目标**：APP 服务端仿真的首要任务是在 09:25–09:30 完成当前合法批次，
获得真实的决策、委托和成交/无成交观察。历史取证和最终会计独立收口。每个有效
交易日都是不可补回的实验机会；无合格候选的已证明无交易也有价值，工程漏执行
必须记录为失败，不能靠补单、回填、强行买入或改成 `no_action` 补足样本。

**历史事实与当前影响分开**：昨天买卖成功、失败、预期权限限制、补丁已部署、
旧单终态未证、费用待核是不同状态。旧 `UNKNOWN` 约束原单只能对账、不得重发；
该标签本身不证明今天现金不足，也不授予全账户、全代码停买的理由。当前真正
受影响的资金、潜在持仓/敞口、同代码和重复订单须按新鲜账户证据界定。既有
资金、单位净值、高点/暂停、报价、策略、账户与 exact-once 门继续逐项证明。
本节明确区分“禁止重用旧批次资金证明”与“用新鲜证据建立独立新批次”。

**2026-11-11 普通委托有效期修复**：原生普通数值限价委托按原交易日当日有效。
已证明为该原生路径、原意图日期与创建时点匹配的前日 BUY，未成交部分在后续交易日
的未来现金占用为零。新鲜、同账户、完整且覆盖旧代码的当前持仓读回决定其潜在历史
持仓上界，先扣除已证明的 Book-B 自有股数，再按剩余当前股数和当前价格约束未归属
敞口；同代码多笔旧单共用该数量上界。当前无持仓时该旧单的潜在当前敞口为零。
缺持仓完整性时保留原保守敞口，原生普通委托路径未证时保留原资金边界；同日未决、
原单矛盾、账户及同代码门继续核验。原 UNKNOWN、claim、成交待核和最终会计仍保留。
新隔离证明使用 v2，既有 v1 按原算法精确读回。委托失效证明与历史是否成交分别留证。
普通原生路径须由原 submit claim 首次落盘的 CLAIMED 回执证明；后来对账适配器的
template 标记只证明查询来源。当前 v2 以 `submit_origin_bound=true` 绑定该校验，
旧版缺此绑定的 v2 保留历史精确读回，当前准入由新鲜快照重新生成绑定证明。

**经济隔离的完成条件**：保留旧单及其 claim、未知成交和最终盈亏；用可验证的
当前现金、已证持仓、旧单可能的剩余数量/金额及潜在敞口形成保守边界，证明新
买入不会重复动用资金或超敞口。已反映在可用现金的冻结不得重复扣作亏损；
未反映的潜在占用不能漏计，未知资产不能凭空抬高 NAV。边界可证明时仅约束
受影响的资金/代码，独立合法交易继续；边界不可证明时，暂停无法证明安全的
新增 BUY 范围，明确具体缺证、局部或全账户新增 BUY 范围的依据，由原 owner
优先恢复这一能力。保护性 SELL 继续按独立自有 lot、当前可卖量和行情/订单门
判断。不能仅列历史状态名单扩大停买范围。会计未闭合保持最终 PnL/正式结算
未知，不等于当日全部交易失败。详细资金语义继续由 §6 约束。

**遗留问题处置记录**：EOD 在原有每日执行复盘与 EOD→Weekly `items` 中维护
稳定问题 ID、原订单/根因类、业务限制、修复版本、测试/自然验收、正式订单状态、
当前经济影响、下个合法交易窗口的恢复动作和 owner。账户权限已排除、代码已修
待自然验收、历史审计未决、当前真实依赖、具体用户操作分别记录，不能用一个
`resolved/open` 布尔值代替。已知且已隔离的问题按条件重验，不每天重新当成
全新事故。聊天记忆帮助定位，正式结论须绑定原件与版本，不能成为第二本账。

**盘前恢复职责**：交易日和原 runner 启动后，原 owner 在 09:20 前读取上述
遗留处置、当前部署和实际保护门，预判今天的影响；09:24 按原流程复验会话。
本地异常进入“取证→判断真实依赖→最小修复/隔离→必要验证→原合法入口继续”，
只有不可逆动作保持不重放。早于开盘的可修复 blocked 不是整个任务已完成，
不能在 09:01 仅归档并等待用户于 09:25 再叫醒。原进程仍活着时保留它；已退出
时先修复依赖，再使用有证明的同 owner、零效果、原预算继续入口。消耗继续
claim 前须说明依赖或恢复能力发生了什么变化；不可重复相同失败、清 claim、
链式续接、换 owner 或延长原截止。缺少合法恢复原子能力本身属于待修工程故障。

**“创造条件”的含义**：提前完成凭据和来源准备、修复本地依赖、按权限补位、
界定可用资金范围和恢复受控执行能力。策略永久改进、较完整回归与复盘随后进行。
不把测试时段关闭当作停止生产修复的理由；工程 APP 测试仍遵守测试时段。
保持原 COLD/UNKNOWN 模式、篮子价、整手、账户、资本权限和重复副作用边界。

日/周复盘按 [EOD_WEEKLY_FEEDBACK](EOD_WEEKLY_FEEDBACK.md) 的因果与下一窗口
验收要求完成。规则已经明确不等于运行代码已经实现；每个修复分别证明源码、
测试、部署采用及下一自然窗口。2026-10-30 的证据、失误与实现缺口见
[开盘 5 Why 复盘](reviews/2026-10-30-opening-5why.md)。

## 2. 架构原则：LLM 不进确定性回路

| 层 | 负责 | 是否有 LLM |
|----|------|-----------|
| **确定性脊柱** | data / fill / stop / 记账(book A/B/T) / 安全 / 契约校验 | **否**——纯确定性代码，回测与实盘**同一份** |
| **Agent 皮层** | 判断：每日 posture、异常分诊、强持有例外、研究方向 | 是——结构化包进、结构化决策出（入审计日志） |
| **Benchmark / Watchlist / Research Cohort 中间层** | `reference/experience/cohorts/*.yaml`（定义）/ `output/cohorts/cohort_snapshots.jsonl`（逐日快照）/ `output/research/*.jsonl`（护栏输入）：承接 raw pool、老师点名战果、本地标杆买入与待研究观察名单 | 否——**authority=0**，只供复盘、观察、`research_run.py`，不直接进买入/卖出/记账 |
| **复利记忆** | cache.db / decision_journal.jsonl / HYPOTHESES.jsonl / training_rows / model（全局 `state.db` 投影尚未实现；APP Book B 金融分录另由 §6 的 `accounting.sqlite3` 提供） | 否 |
| **判断先验（小草蒸馏）** | `reference/experience/distilled/*.json`（逐篇结构化提取）/ `docs/XIAOCAO_PLAYBOOK.md`（道-法-术-纪律 + 实时盘面判断模型）/ `reference/experience/REGIME_TIMELINE.md`（dated posture）/ `reference/experience/xiaocao_hypotheses.jsonl`（**candidate** 假设账本，非 verdict） | 是——**仅** agent 皮层判断/叙述先验；**无脚本读取**，不进脊柱 |

**MUST NOT**：让 agent 直接计算成交价、改账本余额、决定是否真实下单。这些只能由脊柱确定性执行；agent 仅产出"判断"，落入决策日志。

**MUST NOT（判断先验）**：不得让 playbook / REGIME_TIMELINE / xiaocao_hypotheses.jsonl 的先验进入 fill/stop/记账/安全，或据此**自动调任何 param/threshold/profile/model**。candidate 假设**不是 verdict**，对脊柱权威 = 0；升级须经过 `research_run.py` 护栏、`kronos_screen/HYPOTHESES.jsonl` 和 §10 的证据、通知与资金权限边界。

### 2a. 已授权的有界 KOL 当下判断（2026-09-07）

家庭长桥仓位由灰常亮服务端维护，Xiaocao 只通过 LiangHui MCP 消费，不持有券商凭证、不登录券商、不导入 Book A/B/T/KOL-US。家庭上下文的兼容 `as_of` 与 `read_at` 表示读取时间，不证明仓位新鲜；`broker_positions_observed_at` 只来自可读、已完成、family/connection/version/每项 receipt 引用一致的券商回执。观测超过 30 分钟、授权失效/停用、同步失败、缺失未证实或证据不一致，必须携带 `broker_positions_status=degraded` 与逐连接证据；不能把读取当作新的成功同步。完整 API 首次确认缺失的证券或现金已经归零、尚待第二次观测归档时，仅在完成回执显式覆盖缺失 symbol/currency、数量及金额为零且来源/version/receipt/时点均匹配时，仍属于新鲜 API 观测；截图或无覆盖证明的待归档行继续降级。未纳管的原有家庭资产仍保持原读取语义。此状态供家庭适用性评估使用，不替代上述各 Book 的执行账户证据。

用户确认新增判断接口，不要求每次当下判断先完成研究 PASS；这不把原始
KOL 断言、候选假设或报告升级为策略真值，也不替代永久参数升级的 §10 证据与通知门。
小草用于短线体系及适用环境，其余已登记 KOL 用于因果逻辑、主题和风险；
不得仅按持仓名称或关键词裁剪信息。完整语义库存保持全量，但模型运行上下文只消费 writer 显式分类且可操作的短线子集。灰常亮报告及观点/评估/关系是事实源，
本地只保存可重建的 hash-bound 缓存；远端发现仅能证明已登记 ID 的覆盖。

语义分析产出兼容的 `kol-trading-decision.v1/v2/v3`，由不同 Agent 完整复核来源忠实性、
重要观点覆盖、当下适用性及反证，并绑定精确 decision hash。
`kol_policy.py` 仅确定性解释这个受限接口，不自行理解自然语言或生成信号：

- Book B 模拟/实盘：既有合格候选的买入缩放 `0..1`、精确代码跳过，以及
  既有可卖 lot 的 `KOL_DISCRETIONARY_EXIT`。此外，只有来源 `author_id` 精确为
  `kol-xiaocao`、引用原文片段并经独立复核的 v2 `xiaocao_mode_overrides`，可把
  小草当下明确要求跟随的模式提到模式轮动之前。它只在同日不可变 Book-B
  freeze 已有候选中每模式取一只，最多仍为三席位；可覆盖历史收益造成的
  `COLD`，不得恢复证据缺失的 `UNKNOWN`、北交所、不可成交行或新增代码。
  不得增加席位、本金、杠杆或原预算上限；跳过后的槽位留现金。Book T/KOL-US
  不因此新增实盘或确定性执行权限。
- 2026-11-02 用户授权 v3 在原冻结池内参与模式/赛道选择和候选重排。有序的
  prefer/deprioritize 只重排已合格 ACTIVE/PROVISIONAL 候选，沿用三席、每模式一只、
  原 target_weights 和确定性同分排序；不改策略分数、参数或原冻结字节。COLD 仍仅可
  由上述小草显式跟随恢复。偏好含精确来源原话、当前适用性与明确冻结事实条件；赛道使用
  原行标准行业/板块代码和经独立复核的不可变映射，不按名称关键词推断。
  模糊/条件未证实/反证未解决的偏好不生效。v3 及 review 绑定原请求与完整
  date/run/strategy/snapshot/raw/count/checkpoint，父级明确复核 selection_preferences；
  publisher 核验原话和映射。APP/Paper 共用纯选择器，资金与执行门继续独立。
  daily morning 先提交完整 baseline，再只读已接受准备生成 authority=0 推荐预览，
  展示 baseline→KOL 差异及回执；不等待 APP 账户或启动另一模型/生产者。
  缺失/过期/来源改变回原推荐并明示降级，预览不算正式政策采用。
  完整语义、政策形状与显式条件在盘前准备；当原 packet 的来源/观点无变化、所有可执行
  条件已证实且没有影响本次效果的未解决语义条件时，可确定性装配待审核 v3 草案，原父级仍须核验当前
  事实、独立审核并经当前来源验证发布；准备审核不得冒充正式 review。需要新语义判断
  才进入原有 warm worker 分支，预算不够保留原门，不延长截止。
  若盘前父级另行批准 defer_if_no_effect，原来源/全量 delta 未变、当前条件满足，
  且没有可执行候选偏好、缩放/跳过/退出或模式跟随增量时，可以保留所有未解条件并立即
  记录 KOL deferred，继续原基线及独立有效政策/执行门，不再等待模型。此分支不是中性
  判断完成、不发布政策、不覆盖既有效果；新来源或有可执行增量仍走原有评审。
  离线分别计量模型准备、数据就绪到推荐落盘及当前来源验证，验证选择不变量。
  无当时有效 v3/完整成交持有期和费用证据时，不把今天偏好回填历史或宣称收益改善。
- 2026-12-07 用户明确：KOL 的价值须体现于关注方向、候选比较、试仓额度、等待理由与
  退出判断。定性观点不必包含老师精确仓位；老师原话、分析者当前判断、账户风险预算
  分别归属。`analyst_judgment` 可附于既有 v1/v2/v3 与条件模板，绑定所有实际效果及
  五项判断、当前证据、精确来源引用、分析者自定 `buy_scale` 和风险预算理由。
  不把“轻仓”自动翻译成固定数字，也不因缺老师数字而一概等待。仓位仍由既有整手分配器
  及账户/现金/敞口上限裁定，缩放与风控取更严格上限；没有新增参数或资金权限。
  模板保留每一项未解条件，由分析者逐项注明影响范围、阻断或背景理由，并经独立主审
  `analyst_judgment_reviewed=true`。影响当前效果的重要未解条件继续阻断；与该效果无关的
  条件不再全局阻断。旧模板保持原全局门。准备接受和正式发布均核验引用，最终 review
  绑定具体 decision hash，不能复制准备审核。关注与比较只能进入既有 typed preferences，
  等待需给出重评条件，退出只能进入既有可卖 lot 的受限退出。冻结池外机会须独立计划，
  本接口不扩大 COLD/UNKNOWN、候选集合或买卖权限。
- 2026-12-15 用户批准把小草早盘实时观点接入既有盘中检查节点，用于重新观察 APP 与
  Paper 各自的持仓、风险和未执行计划。开盘节点必须先让两个保护分支分别达到终态或
  精确未决回读，之后才可用当日、live、未过期且校验通过的五分钟快照调用私有
  `authority=0` 模型观察；precheck、closing 及保护完成前禁止该工作。输入必须绑定当时
  两账各自检查点，不得混账；Paper 由原保护生产者在完成后绑定决策行、风险收据、
  Automation/Thread/phase，并由本轮 stdout 的精确收据路径/hash 显式传入；APP 必须显式
  传入本轮不可变 archive 路径、run ID 与文件 hash，且运行时刻不得早于 Paper 完成时刻，
  两者身份完全一致。禁止扫描或回退到五分钟内的 latest/上一轮文件。缺失、过期、
  replay、冲突或检查点不完整时保持原确定性
  降级。观察不得发布正式 KOL policy、下单、改账、重置计划、延长快照寿命、阻塞保护、
  触发通知或取得后续执行权。稀疏节点只有在快照到期前还存在原本合法的后续消费者时
  才可进入既有正式语义复核；否则只留同样无权限的观察证据，不能把已过期观点复活。
- 2026-12-15 用户另行批准独立的 A/B/C 影子账本实验。A 原样跟随 APP Book-B 已证明
  计划和成交；B 仅在原复核截止前已实际到达、ACK、未过期且经模型明确判定适用于该批
  或该代码的空仓/退潮/避高风险时，反事实否决尚未认领的新买；C 对同一风险判定仅把
  原计划手数减半并按原交易单位向下取整，且不得超过实际部分成交数量。B/C 不替补，
  余款留现金。在线判断不得阻塞早盘；常态 deferred 可在盘后用原请求、不可变 live
  revision 和原截止做无未来信息的隔离模型重放，但必须标明模型真实延迟未承诺，不能
  伪造 observed/received/acked 或把晚到、更晚修订、已过期/撤回观点倒灌。最高已到版本
  先确定后判有效期；冲突 fail-closed，不回退复活旧版本。语义响应与后续成交/退出分离
  封存，原审核实际结束、首个认领/提交和名义上限取最早可证截止。盘后确定性账本只按
  已证明自有成交、实际卖出和费用口径结算；有 BUY 未平仓保持 pending，无自有 BUY
  单列 no-fill 缺口，不得显示为零收益实测；跨日部分卖出按各自实际卖出日聚合，不得
  压到最后退出日而扭曲回撤路径。
  三账持久、幂等、日末聚合回撤，禁止重复 event、同日排序造回撤、正式账本/订单/通知
  变更或剩余现金再投资。正式连续序列、每个时钟敏感性和盈利反例必须分开报告。
- 普通买入仍须原 ★E/ACTIVE-PROVISIONAL；上述小草显式模式跟随是唯一例外，
  只生成带原状态、来源 report、decision hash 的消费派生行，不改写 freeze。
  两者都继续受板块/整手/资金、行情新鲜度、涨跌停可成交性及所有交易安全门。
  新判断不能
  重建旧订单；已有可能副作用优先同计划 reconcile，未知写动作永不重放。
- KOL 退出允许在合法盘中检查点提出，但必须再次核验正确 Book/runtime、
  来源/审核 hash、精确代码和当前时效，且仍受 T+1、可卖量、报价、流动性、
  双钥匙及 native execution 门约束。不能伪造 `AI_EVENT_RISK_EXIT`，也不能
  将普通软止损的 14:45 权限前移。已有必要硬/事件退出优先，KOL 不压住它。
- 判断寿命由经复核决策显式声明的 `valid_until` 控制，最长 24 小时，通常不跨
  当前交易日；`current_checks` 是带时间戳、hash-bound 的分析上下文，不再另设
  固定 15 分钟 TTL，也不因其自然变旧反复触发 Sol 全量复核。新来源、明确的
  失效条件或 `valid_until` 到期才要求重新做语义判断。实际消费仍必须在自己的
  动作边界重新核验行情、账户、lot/T+1、流动性、资金和 native 安全门；KOL 包
  不能把这些执行事实缓存到 `valid_until`。缺失/过期回基线并显式降级，损坏或
  越权包阻断新增风险、不得产生退出；风险保护与必要对账继续运行。
- 分析使用 GPT-6 Sol `xhigh`，常规调度/采集保留原模型；主 Agent 独立
  复核后才能发布可消费包。审阅字段是审计声明，不是不可伪造的资金钥匙。
  原始报告作者、判断作者和审核者身份始终分别记录。

共同账户风控由 `account_risk.py` 解释对应账簿的有效净值证据：从有效高点
回撤 10% 将新增风险因子降为 0.5；20% 降为 0 且锁存，恢复须另行复核，
不随反弹或进程重启自动解除。它与 KOL/原 kill-switch 取更严格上限，
不重复相乘或放宽单票退出。实盘逐份核验已有结算及新鲜 broker-proved Book-B 净值，
最新应结算日缺失只按下述已批准的当日证据路径处理，禁止用混合总账户或纸盘证据。
高点是初始本金、已验证历史观测和启用后观测的最大值，并非完整历史分时
最高净值；旧结算缺日须显式披露，不能伪造补齐或悄悄重置高点，最新应结算
日缺失按下述当日证据替代路径判断。纸盘缺少完整历史曲线时明确
`history_basis=since_activation`，只追踪启用以来真实标记，不伪造历史回撤。
APP 在用户明确批准的动态资金政策下，以账户绑定的资金划拨链调整单位数，
风险净值继续按原始本金单位计算；原高点与 20% 暂停锁存不重置。实际策略 NAV
与风险单位净值分别列示，划入/划出不计盈利。未验证的资金差异不可重置高点。
缺失/损坏风险证据阻断新买，
不阻断保护性卖出。阈值是试点损失预算，不是经验证最优参数，更不是可保证
成交的止损价格。

**2026-10-12 用户批准的最新结算缺日替代路径**：当前APP动态资金政策已有有效
历史种子，全部既有结算仍逐份核验；账户绑定、资金划拨链、当前全部自有lot数量/
价格与净值方程均已证明且不超过5分钟时，独立BUY可使用当日标记，不因最新应结算
日缺失单独停买。回执保留缺失日期、实际历史高点范围和当日证据；不补造历史结算。
旧SELL同代码BUY、未知BUY/不确定预留、当前订单门、真实风险暂停仍保留，EOD严格。
未分类现金差额的保守可部署余额不是经济亏损证明：当前可验证资金和自有标记只能
形成净值下界时，回执显式记录current_nav_lower_bound，保留有效高点，不新增高点
或20%经济暂停。下界仍高于20%损失线时按保守回撤上界约束独立新买；下界触及该线
而归属/现金尚未闭合则BLOCKED，不把不完整观测锁存为真实亏损。完整观测的10%/20%
规则及已有真实暂停不改变；累计PnL与结算仍使用原完整证明。错误暂停只允许原风险
链及不可变会计观测共同证明的追加纠正；任一后续独立经济状态或高点变化拒绝通用纠正。

来源 → 判断/复核 → 消费 → 原计划/实际账本结果必须可追溯。先验证真实
样本和真实调用点的隔离演练，再推广；前向比较披露费用、未执行、时效及
选择偏差，不把工程测试或 A/B 非配对累计差说成盈利因果证明。

**MUST NOT（cohort 中间层）**：不得把 `benchmark/watchlist/research cohort` 成员直接当成实盘买入。cohort 可以证明“值得观察/值得研究/是老师或本地标杆”，但一条 cohort 只有通过 `research_run.py` 护栏并经过 §10 证据与通知门，才能升级为 emitted strategy 或 param 变更。2026-06-30 经人工确认将 raw-qibao top10 + 电子/20cm 的 `high_open_watch` 6%-10% 子桶和 `limitlike_watch` 升级为 **Book B 模拟盘** emitted modes（`高开标杆起爆` / `强攻标杆起爆`）；这不改变实盘两钥匙边界。

- **运行状态语义**：自动化必须分别记录 `deterministic_status` 与 `supporting_health`。主链脚本成功但 data-health、posture 或 agent-review 支持层不完整时，总状态是 `degraded`，不能伪装成全健康 `succeeded`；支持层降级也不能反写成确定性成交/记账失败。
- **运行证据与最终状态（2026-10-01）**：每次运行保存独立 run 身份、真实 Automation/Thread 关联、源码版本/输入 hash、阶段与终态；详细证据独立保存，摘要不打印凭据或全量上下文。重复支持事件可聚合计数，首次失败、原因变化、订单不确定性和最终退出不可吞掉。实际进程非零退出优先于日志中的 `done`；最终审计失败不得报告全健康。运行中的源码变化须被隔离或明确失败，不把后来通过的语法检查当成原进程验收。
- **账本身份是会计主键**：`positions.jsonl` 与 `paper_trades.jsonl` 的每一行都必须显式写合法 `book=A/B/T`，所有现行写入端缺失时 fail-closed。读取端的历史兼容默认不能充当修复；旧账只能由专属 writer source 或唯一匹配的 code/date/shares/price/PnL 证明后回填，并记录前后 hash 的 repair audit。

---

## 3. Book A — 验证参考口径（永不被监控）

- **口径**：买入 = 与 Book B 对齐的最终实际纸面成交价和规划手数 `book_b_fill[D]`（同一批 fillable picks、同一份 ★E 整手分配、同一套 §5 首分钟最高价保守成本与既有入场资格）；卖出 = **下一交易日收盘** `close[D+1]`；**无 stop**。
- **唯一实现**：`paper_record._record_book_a`（建仓，复用 Book B `entry_price_basis`/fill metadata）+ `settle_book_a.py`（盘后结算，幂等）。
- **角色**：纯会计账本 + **kill-switch 传感器**；永不被 `live_monitor` 触碰或 stop 管理。
- **MUST**：book A 行（`book="A"`）与 book B 互不阻塞建仓；settle 只用 `close[D+1]`，幂等。
- **A/B 归因口径**：累计 account realized 差只是一条会计信息，样本数/仓位/结算进度不同时不得解释为止损帮助或伤害。退出层描述性比较只纳入同 `code+entry_date+entry_price+shares` 且 A/B 均已 closed 的逐仓配对，以 `realized_pnl / entry_cash_out` 的归一化收益计算 B-A pp，并同时披露 eligible n 与 share/price/open/missing 排除数；统计本身不构成因果结论。

## 4. Book B — 实盘策略口径（分阶段出场）


- **APP 买入权限过滤（2026-10-29 用户确认）**：当前 primary APP 仿真账户未开通科创板。
  新 BUY 在选席位前跳过沪市 688/689 证券，记录 `APP_STAR_MARKET_PERMISSION_UNAVAILABLE`；
  只在原不可变候选中，按原排名及已有效的精确 KOL 模式跟随顺位检查后续合格候选。
  补位沿用原批次最多三席、每模式一只和权重规则，不增加原可选席位数；普通
  COLD/UNKNOWN、明确不可成交、资金/风险/市场/同代码原单门保持。账户过滤及补位
  单独进入 final-plan 权限归因，共同策略选择指纹保留过滤前语义。已有 SELL/原单
  reconcile 不受新 BUY 过滤影响；权限不足不能改写已提交原单的 UNKNOWN。
  Paper A/B/T 保留各自规则；已登记的 authority=0 APP 前向模型保留原协议和科创板候选，
  回执显式记录权限过滤未应用，APP/model 对比先报告账户权限差异。任何模型协议变更
  另行登记，不改写旧账户或历史结果。

- **阶段一执行缝**：`src/xiaocao/live/trading_execution.py`、
  `scripts/book_b_execute.py` 与独立的 `scripts/book_b_live_morning.py` 提供
  可审计的 broker-neutral probe/prepare/reconcile/recover 边界。09:00 live
  morning 只消费当日冻结的确定性 ★E 与 broker-sourced allocation facts，
  不调用或等待 `auto_daily.sh morning-execute`，不读取模拟成交，也不写
  canonical paper ledger。该 seam 只走方正证券原生 App；不得初始化、登录或
  调用 OpenCLI 作为账户、资产、持仓、委托、成交、填单、提交或对账的一部分。
  全新 BUY 的 allocation 从同账户当日原生持仓页面直接读取可用资金，绑定完整表结构、实际可用字段及自有 lot 标记。已有可信结算后，当前 ownership chain 即使因后来已证明的成交变化，也可重放全部 hash-bound 自有成交并用当日 APP 持仓标记当前 Book-B lot；当前动态 NAV/自有敞口按§6验证；未迁移历史策略仍取旧结算与当前 NAV 较低者、敞口较高者。风险回执保留真实缺失结算日期和降级原因。前日自有 SELL 按§1b的2026-10-12修订延后历史查询，不全局阻断当前动态资金政策下其他代码的新 BUY；新鲜零成交证明可复用但不是该路径的前置门。旧单仍未决、仅精确对账，同股新 BUY 继续阻断。余额、可取、混合总资产等审计字段不作为全新 BUY 的前置门。恢复和完整生命周期对账仍要求下述完整快照及恒等式。原生 App 没有 mock/live 数据
  namespace，完成或失败后必须记录
  `native_environment_restore_not_applicable`，不得伪造恢复 mock。非空 freeze 还必须绑定实际同日 snapshot 的 canonical
  SHA-256 与行数，且 digest/run id/producer strategy Git SHA 必须由 queue producer 在冻结时写入 manifest。
  当前 producer 按§1c先提交原 capture checkpoint 与执行包；历史 queue producer
  在任何 agent review 写回前原子物化 `book_b_live_freeze_<date>.jsonl`。dated
  artifact 已存在但 hash 不同时禁止覆盖。两个 consumer 重新核对原不可变副本
  或有原 checkpoint 证明的同内容恢复引用，不能用稍后追加或情报富化后的
  `signal_snapshots.jsonl` rows 重定义 freeze。资金账号只在
  进程内将页面掩码与 Keychain trade-account 元数据比对，持久化绑定 hash；资产
  回读必须是当日且不超过 5 分钟。allocation capsule 必须将结算基数来源、NAV、
  可用现金、当前敞口和券商资产摘要一起纳入 canonical SHA-256，且券商摘要现金
  必须与顶层现金一致。混合券商账户的“总资产/证券市值”不得冒充
  Book-B NAV/敞口：当前 APP 部署按§6批准的动态资金政策计算，全部已证明可用资金
  可供小草调度，手工持仓不吸收；历史 30,000 元仅保留为原始盈亏/风险单位基数。
  未迁移的历史账簿仍使用原基数，不得改写历史回执。
  一旦已有 Book-B owned fill 而尚无结算 NAV 回执，后续批次以
  `LIVE_BOOK_B_SETTLED_NAV_RECONCILE_REQUIRED` fail-closed。唯一实盘写路径固定为
  Founder `native-app` 的普通买入/卖出表单：它只表达单证券的精确数值限价和整数
  数量；BUY 必须为 100 股整手，SELL 则允许将 broker-proved owned lot 的不足
  100 股余额一次性卖出，禁止把部分成交形成的零股永久卡死；BUY 数值限价必须在 execution boundary 向下
  对齐 0.01 元股票 tick，禁止四舍五入越过原始限价；条件单、网格、定时/定投、集合竞价、
  TWAP/VWAP/POV/冰山及价格/时间分段均因引入触发、相对价格、重复、竞价或拆单
  语义而不得替代。09:00 初次 App 预检后按§1b静默至09:24；
  此时 `forward_eval` 的事后 `executable_fillable` 尚不可知，字段缺省不得冒充 false，
  但显式 false 仍必须拒绝，并由 submit 前实时 market guard 决定当下可交易性。
  BUY 最早 09:25 可提交到 APP 柜台排队；未报/待报/正报的唯一委托号只证明柜台接受，不证明交易所已接收或成交。SELL仍从09:30起。全新BUY提交前通过账户绑定、下述针对本批的原生读回与
  同次 positions 五字段资金摘要、
  可对账能力、表单回读、市场 guard 与双钥匙。market guard 可把 proprietary feed 的 `HH:MM:SS:毫秒`
  时钟绑定到 immutable trade date，并仅把上游 UI 已定义的连续竞价 `T` family
  （`T` 或 `T` 后接数字）归一为 trading；其他未知前缀继续 fail-closed。
  若同一 BUY intent 在任何 submit claim 之前因本地/只读 prepare 修复而令原先有效的
  market guard 超时，只有在 read-only prepare 再次证明 `submitted/saved/started=false`
  且表单已清空、execution state 仍为 unclaimed、无 broker order-id/chain uncertainty、执行时仍在
  `09:25–11:30` 或 `13:00–14:57` 时，才可为原 plan hash 持久化**恰好一次**不可变的
  no-cache guard sidecar。sidecar 只能更新交易状态、当前价、权威跌停价和观察时间；代码、
  方向、数量、限价、basket、allocation proof、plan id/hash 与资本授权全部不变。它必须先
  执行 basket 放弃线和全部 market guard，已有 sidecar 只复用不覆盖；过期、越 basket、
  数据不可得或任何 terminal/claim 状态均停止，禁止第二次刷新、复活 terminal plan 或补发。
  OCR 不采用“两帧完全一致”作为真值：单帧必须证明预期表头、表格几何和完整行结构；
  只有首帧结构无效时才允许一次定向重读。证券名称没有订单匹配权限；证券代码、方向、
  价格、委托数量、委托编号、成交数量和状态必须通过精确形状/范围校验。唯一例外是定向
  重读后的两类有界冗余证明：(a) 当日委托只有 `成交数量`/`状态说明` 属于低置信字段，
  逐行裁决：所有关键格置信度均>=0.50的严格行可以有正成交；低置信行仅允许成交数量为空或零、状态精确映射为 working/cancelled/rejected。独立当日成交表按
  order-id 汇总必须与每行成交数量精确一致；(b) 撤单目标的 order-id/code/price/quantity 已精确且唯一，
  唯一低置信字段为方向，二字 OCR token 以 `入`/`出` 结尾并与请求方向一致。前者必须把
  submit 前 baseline 与 submit/recovery 后 readback mode 分相记录，禁止后者覆盖前者；
  成交数量单格被识别为 `O`、`o` 或 `◎` 时，只能在第二次读取的上述零成交分支内，结合该行成交价
  严格为零与独立成交表按委托号严格为零，记录原字符后归一为 0；代码/价格/委托量/
  委托号不做字母替换。Python 统一拥有定向重读，helper 单次捕获，避免两层重读相乘。
  撤单按目标行的代码/委托号/价格/数量置信度及方向证明选取；无关行的状态/成交数量
  置信度不能否定已证明的目标身份。选择后再读同一行身份，重排或换行则停止点击。
  后者必须记录 selection proof mode 并继续证明唯一复选框
  视觉变化；任何低置信非零成交、未知状态、其他低置信字段或多行匹配仍 fail-closed。
  prepare 前必须读取全部当日委托编号，并证明目标
  `code+side+price+quantity` 零匹配；durable claim 后只允许一次 submit。点击后只有
  恰好一个目标 tuple 且委托编号不在 baseline 的新增行才能 `receipt_mapping=true`。
  有界 BUY 批次另允许原生成功通知证明柜台 ACK：账户与准备 tuple 精确绑定、单次确认成功、
  `委托已提交` 唯一数字合同号不在整批 baseline/已收单编号中，并持久化原始 action/result 与 claim。
  此时 `fill_observation_pending=true`，零是尚无已验证成交，不能宣称零成交或成交终态；
  成交按 `order_id+code+side` 唯一绑定，累计成交不得超过委托数量。broker 未提供的
  strategy-id 由 durable claim 派生的本地不可逆标识补齐，不得替代 broker order-id。
  最终点击一旦可能发生，缺任一回执证明即进入 `UNKNOWN/reconcile_only` 且
  `retry_allowed=false`，绝不自动重试，后续只能按同一 plan/order-id reconcile；prepare、
  submit 或 reconcile 任一阶段曾进入 chain-uncertain 的计划，即使随后查到 partial
  也永久禁止自动补单。live reconcile 必须映射回前次已证明的同一 order-id；不得用
  新 order-id 复用旧 claim 标识。
  durable claim 必须同时持久化 submit 前完整 order-id baseline 与 claim id；跨进程
  UNKNOWN 只有在该 baseline 之外恰好出现一个 exact tuple 时才可恢复 order/strategy
  mapping。缺 baseline/claim、重复 exact tuple 或关键字段不完整一律继续 UNKNOWN。
  历史查询必须由同一次原生捕获证明目标日期控件范围、全部页面覆盖与完整行数；
  无论捕获是否完整，都保留脱敏原生读回及归一化读回的不可变原件；执行回执引用原件路径、hash与来源时点，不能只有不可复核的摘要。
  请求日期或捕获后过滤可见行不能证明查询覆盖。范围/完整性未证时明确记录
  history query incomplete，保持 UNKNOWN/reconcile_only，不认定目标不存在。
  当前查询事实与旧观测分开保存；旧观测以原事件、时点和 hash 引用保留，
  不把旧状态、匹配数或解析错误冒充当前捕获事实。
  已取得成功提示 order-id 但尚无完整映射/strategy-id 时，恢复仍调用同一 durable claim
  的 exact-delta 恢复器并约束原 order-id，不能因已有号码而跳过映射恢复。
  无 order mapping 的 `REJECTED` 只有同时证明 submitted/saved/started 均为 false
  才能作为“未点击”的终态，否则同样进入 UNKNOWN。无 order-id 的前日 UNKNOWN
  不得通过“当前没有记录”推断未提交；没有 broker order-id 的历史 UNKNOWN 保持
  UNKNOWN/reconcile_only，绝不触发 submit；不得把“当前没有记录”当成 absence proof。
  每个普通 Book-B live plan 必须在 prepare/submit 前把完整 canonical intent 与
  plan hash 原子写入 `output/live/book_b_live_execution/plan_intents/`。进程恢复时必须
  先以该 intent 和原 execution event hash 对账，不能用新的时钟、现金或 allocation
  重建订单，也不能再次 prepare 或 submit。durable `CLAIMED` 表示 broker side effect
  可能已经开始，必须立即升级为 chain-uncertain reconcile-only，并与 UNKNOWN/
  SUBMITTED/ACKNOWLEDGED/PARTIAL/RECONCILING 一样阻断首次资金基数复用。ACK 取得
  order-id 后仍须沿同一 plan 继续 reconcile；跨进程恢复只允许 broker readback，
  不允许重开表单或重发动作。只有 hash-chain 完整、同一 mapped order、账户绑定和 broker
  CANCELLED/REJECTED 零成交终态都证明后，才可释放该零成交订单占用的首次基数；任一
  正成交仍要求 settled-NAV 回执。只有首单回执从未歧义、且 reconcile 明确证明
  原单终态、撤单/拒单、fresh market guard 和剩余
  数量时，才允许最多一次受控 replacement；总 submit attempt 上限为 2，且该上限
  在唯一 submit boundary 再次强制，不依赖调用路径。
  原生填单/清空、查询、账户绑定、真实提交和 exact-order 撤单已在本机验收：数量框
  只发一次 Return，随后只按当前确认窗唯一原生按钮；连续 Return/Y 禁止。提交成功只认
  合同号与新增 exact tuple。撤单副作用前也必须落 durable cancel claim；进程中断或结果
  未知后只回读同 order-id，禁止第二次撤单动作。唯一的未执行关闭是 helper 明确返回
  `cancel_target_not_unique` 或 `cancel_controls_unproven`（代码保证在任何撤单点击前返回），且持久回执中撤单点击、
  点击证明、确认均显式为 false；再次按原 order-id 证明仍为活动订单后，可追加关闭
  该未执行 claim 的事件并为同单创建新 claim。历史不覆盖；超时、缺失字段、可能点击
  或任何未知结果均不能使用该例外。撤单只认同 order-id 的 `已撤` 回读，且
  无论最终为 CANCELLED、与其他终态竞争或 UNKNOWN，均必须分别保留 helper status、
  helper 报告的点击事实、exact click proof、确认是否按下和 selection proof mode；不能因
  确认或字段证明不完整，把一次可能已经发生的写动作降格成无副作用失败。
  自动 replacement 仍由
  native adapter 禁用，任何需要补单的状态继续 fail-closed。App 重启后的 CAPTCHA 是
  独立慢恢复面，不属于毫秒级热路径，且绝不替代现行
  `paper_record.py` 单写者。任何未来 SELL intent 必须来自本节
  `live_monitor` 已授权的 Book-B 退出事件和可卖 lot，不能由普通冻结行反向
  生成。
  live 逻辑账户固定为 `primary`，资金迁移仅由用户明确授权的单次
  `migrate_book_b_available_capital.py --apply` 完成；复用既有 Keychain 两钥，不创建或
  轮换密钥、不延长签名授权有效期、不改变 side/code scope。常规 Automation 不调用
  迁移或铸造授权。execution events 中只要出现 submitted/acknowledged/partial/filled/unknown/
  claimed/reconciling，或任何正成交数量，即使 ownership evidence 落盘失败，也不得再次
  使用首次基数。

- **服务关闭拒绝回执**：无柜台号且无成交的原提交可从唯一原生“4-关闭状态／应在3-就绪状态执行”拒绝提示取证，必须绑定账户、当前表单完整经济字段、原plan hash与submit claim。先将证明持久化为UNKNOWN，下一次同单对账才确认该信息提示并进入REJECTED；已有委托号/成交、不同claim、未持久化证明均不适用。它不重发提交，不把账户快照或窗口消失本身当作拒单证明。原不确定历史保留，终态另记。
- **柜台批次热路径**：全新 BUY 批次只检查直接可用资金、本批代码的必要持仓、完整委托ID集合与本批精确tuple；旧委托的状态/成交数量、无关持仓估值、混合资产恒等式和撤单页面不属于前置门。原生helper必须证明表结构完整，所有行代码和委托ID及相关tuple字段置信度仍严格验证，身份不清不能静默过滤。只有实际提交前一次填单读回，不预先填单再清空重填。同一账户 writer 锁与 APP 会话锁贯穿，最多5个不可变计划（生产策略仍最多三席），整批金额含买费不得超过已证明可用现金。缓存仅存本次提交栈、60秒到期，绑定全部 plan/hash，离开提交阶段立即清除。风险按已分配预留整批评估一次；每单仍重读当前 KOL 限制并通过市场、账户、资金授权、精确表单与durable claim。成功通知证明后直接推进下一单；缺失/异常通知退回原有精确表格证明，并禁用余下批次缓存，不重复资金动作。整批后才查成交和完整账户；已有 claim/恢复、SELL、撤单不得复用该缓存。计时同时报告预检、连续柜台收单与两者合计，不能仅把工作移出计时范围。
- **早盘批次提交与成交解耦**：同一账户writer锁覆盖冻结后账户分配、全批不可变intent预留及连续提交；底层逐单写锁可由同一线程重入。沿用整批allocation proof，不按每单现金重新分配，不扩大最多三席策略。每单精确plan/hash、账户、claim、唯一order/strategy映射、已观察成交与剩余量结构及无不确定链证明后（成功通知ACK显式保留成交待核标志），ACK/PARTIAL即可继续下一个已预留计划；未知或证明缺失立即停止后续新增写。整批提交后才逐轮对账，ACK永远不是FILLED。每笔柜台接受的证明时刻及09:28/09:30达标状态独立留证；缺少回执不能算提交达标。审核等待最多120秒，新条件优先早盘请求最迟09:27:30、旧请求仍为原09:27，完成或缺证立即返回，之后使用既有有效判断或明确降级回基线，为整批提交留余量；这只约束支持层等待，不降低来源/独立审核要求，不关闭或复活交易计划。

- **实盘全生命周期**：`BookBOwnershipEvidence` 只接收 native broker 已证明的
  partial/filled 增量，以及 conclusive cancelled 终态中尚未落盘的正成交增量；
  ownership 首写失败只能从 terminal execution receipt 幂等修复，不能触碰 broker；
  `book_b_live_lifecycle.py` 校验其全局 hash chain，并结合
  同一资金账号当日不超过 5 分钟的 positions / today-orders / today-trades 三张
  行表，以及同一次 positions capture 内嵌的资产/股票市值/可用/余额/可取资金摘要，
  投影 Book-B 自有 lot、策略子账户现金、当前敞口和退出费后 NAV。独立“资金明细”
  页面只可诊断，不是 lifecycle/EOD 必需门。常态资金恒等式严格为
  余额+股票市值=总资产，且 0<=可取<=可用<=余额；仅对三表 account snapshot，
  同一快照的 today-trades 表已证明正数量同日成交时，才允许严格的
  可用+股票市值=总资产分支：SELL 后必须为 0<=可取<=余额<可用；BUY 后必须为
  0<=可取<=可用<余额。方向、价格和数量必须来自同一三表快照的精确成交行；缺失、
  撤单或反向成交不能证明成交分支。当前 APP 还会在 BUY 未成交时冻结本金及费用预留，
  并将资产显示为可用+股票市值；因此 account snapshot、native probe 和 lifecycle
  可由同账户同日 working/partial BUY 行独立证明冻结分支：唯一委托号、有效价格与
  正未成交余量，其限价本金之和必须为正且不超过余额-可用，且仍严格满足资产等式及
  0<=可取<=可用<余额。未知状态、已撤/废单/SELL 不得证明 BUY 冻结。
  保存原始余额、可用、订单号、本金和未分解预留差额，不从单次观察推导费率，不把
  冻结当成交或损益；混合账户的该差额仍不进入 Book-B NAV。live allocation
  facts 的历史/恢复分支仍可用严格三表冻结证明；全新BUY使用上文独立buying_power回执，只消费APP直接显示的可用资金。两者都不改变Book-B NAV、敞口或批次额度；不取消、重试或收编额外委托以消除差额。完整对账回执持久化实际闭合等式的
  `asset_equation_cash_field`。两者均不精确闭合或字段顺序不成立仍 fail-closed，
  禁止用持仓行反算、近似或补造缺失资金字段。Vision 返回的 token 数组顺序没有
  语义权威；资金摘要只能认完整 label/value token，或同一视觉行内标签右侧最近的
  数值 token，缺失、低置信或几何歧义继续视为未证明。
  BUY、NAV、EOD 的 positions/orders/trades/account-summary/allocation 纯读取若因
  结构、时效、严格资金恒等式或跨表一致性瞬时失败，先有界重读完整快照；
  不能把缺失字段填成已核验。保护性 SELL 在完整快照不可得时可走独立
  `sellable_only` 降级路径：只使用当前 APP 账户绑定、代码和可卖量决定本次
  可提交数量，其他订单/成交/资金/结算标记为未证并留待对账。成功回执保留
  只读动作、尝试次数、历史失败码及实际证据等级。账户/日期不匹配不可降级；
  broker 写动作按 durable claim 的副作用证据判断，不能因读取失败盲重放。
  Python native 端口采用独立 `book-b-sellable-only.v1` 投影及提交前数量证明：
  60秒内同账户/同日完整持仓结构、所有代码和相关数量格严格核验，自有 lot 重放与
  T+1保持；prepare 仍核对全部委托ID和目标tuple。现金/NAV/估值为空，完整会计与
  EOD不消费这个投影。部署验收分别保存隔离端到端测试、真实只读证明及未来原单
  自然结果；测试通过不能证明未来成交。
  券商混合账户现金/总资产永远只是交叉证据，不能进入 Book-B 子账户计算；券商同
  code 持仓必须覆盖 Book-B owned shares，否则全链 fail-closed。券商可卖数量是
  账号级事实：Book-B 当日 lot 始终按 0 可卖处理，即使同代码人工老仓使账号显示
  可卖；只有前日及更早 lot 才能承接该数量。SELL fill 必须从
  durable intent 反向证明 `owned_lot_id`，不得从人工持仓或纸盘账本补造归属。
  `book_b_live_intraday.py` 复用与纸盘相同的 `exit_policy`，但只监控这些实盘 lot：
  opening/sparse/14:25 仅交接 `HARD_STOP` / `AI_EVENT_RISK_EXIT`，普通 trailing /
  composite 只记录 deferred；且仅中国时间 14:45:00–14:56:59 的 `closing`
  checkpoint 才允许 `TRAILING_STOP` / `EOD_DISCIPLINE_1455`，提前、迟到或错日
  调用必须 fail-closed。每个 SELL intent 绑定 lot、同日 fresh proprietary quote、
  当前买一有量时低一档、买一不可靠时以最新价下浮 0.5% 的普通限价（均不低于跌停价）、决策原因/阶段/时间和 broker snapshot
  hash；T+1、当前 APP 不可卖数量、跌停无买盘、缺少必要行情字段或非连续竞价
  禁止新 handoff。同日同 lot 已有 intent 时沿原 plan/claim 推进，不制造第二个
  同日计划。前日及更早同 lot SELL 即使仍 UNKNOWN，若当前 APP 账户绑定和可卖
  数量证明可卖，可在新交易日按当前自有 lot 建立新的 SELL plan；旧单继续未决，
  两单身份、成交、持仓及后续会计分别对账。正常路径读取完整三表和持仓；
  紧急退出最低可凭当前 APP 账户绑定、代码和可卖量继续，不把缺失订单、成交或
  资金字段补造为已核验。执行端口再次探测当前可卖量，数量不得超过当时 APP
  可卖及 Book-B 自有 lot 的剩余份额。其他 lot 的合法退出不因一个未结单全局
  停下；每笔写入仍串行持锁，保留独立 durable claim 和回执。新 BUY 仍以当前
  可用资金、已验证 owned lot、保守 NAV/敞口和风险限额独立约束。
  原 intraday owner 在启动时持久化120秒准备/交接/回读预算，截止不晚于14:57。
  串行交接完成后，只通过 `reconcile_existing` 对已claim的原单继续终态回读，等待
  期间不占APP/账户锁；保留checkpoint owner锁。ACK/PARTIAL/UNKNOWN显示pending，
  截止或读取故障保留精确未决回执与进度，不补单、不退款预算、不启动第二个runner。
  后续lot发生错误仍保留此前订单及回读结果。回执与本地观察时长不能冒充成交时间。
  每个 live checkpoint 还必须持有独立的非阻塞 lifecycle writer lock；重叠实例直接
  `LIVE_BOOK_B_CHECKPOINT_ALREADY_RUNNING` 结束，禁止并发切换 native 查询页。
  每次运行写独立 archive receipt；`<date>-<phase>.json` 仅为 latest 指针，碰锁实例
  只能写 collision archive，不能覆盖主实例结果。日间决策写独立 hash-chain ledger，
  不触碰 paper `positions/account/trades`。
  15:10 EOD 先分类当前盘后经济证据，再 reconcile 仍有效的 durable plan；`eod` 入口在中国时间 15:00 前或
  非 trade_date 当日必须拒绝，且用于结算的三张行表最老 observed_at 也必须不早于
  15:00，禁止把盘中/缓存 NAV 固化成不可变 settlement。当前有经济影响的 claimed/submitted/
  acknowledged/partial/unknown/reconciling 仍阻止正式结算；前日零成交的当前标记例外只支持独立交易，不提供 EOD 终态证明。EOD 先取得同账户盘后三表。用户2026-10-21批准：前日零成交自有SELL的原lot已由不同后续订单完整卖出、执行/所有权链完整且当前同代码账户持仓为零、无当前订单/成交矛盾时，原单保持UNKNOWN，但盘后确认任务标为economically_closed并保存hash-bound eod_review。此类旧单不再反复查历史或全局阻断后续日期封账；同代码BUY栅栏和原单禁止重放保留。新证据出现原单正成交、同代码持仓或未处置余额时自动回到有效待核，当前/未知BUY及未清仓SELL仍阻止结算。只有零持仓或时间流逝不能收口。稀疏 tick 对经 canonical intent 校验的前日自有 SELL 保留精确 deferred plan IDs，并允许当前监控取得新鲜 APP 事实后评估独立退出；旧单仍逐单对账。订单、现金、实际费用等待核原因一次完整列入eod_review。仅会计证据未齐时，盘后读取流程为observed/accounting_pending，正式settlement与最终PnL仍待核，不包装为交易失败。仅在其余会计门完整通过后，按实际 broker-proved
  BUY/SELL fills 与最新持仓 mark 写当日不可变 settlement；下一交易日 morning 只有
  settlement ownership head 与当前 ownership chain 完全一致时，才以
  `broker_reconciled_book_b_nav` 作为滚动 NAV/敞口基准；链头变化走上文的
  当前自有成交重放与保守标记路径，不改写旧结算。
  若原 EOD archive 的同哈希结算伴随未终态对账回执，该结算保持原样但从可消费
  基数与风险结算历史中排除，缺日继续披露；后来的订单终态不能追认原先的结算验收。

- **默认建仓集合**：`paper_record.py --pick mode_exec_star` 只成交 `★E`。`★B`（K/P+竞价）和 `★M`（旧模式分轮动）继续前向留样，但没有默认成交权限。
- **唯一模式证据源**：`output/live/training_rows.parquet` 中 `is_live=true`、`book=B`、`executable_fillable=true`、非北交所的 `executable_net_ret`。该标签复用第 5 节开盘成交模型并扣双边费用；理论 `net_realized_ret`、SQLite `mode_history`、实际已买子集和不可交易北交所信号均不得打开模式资格。
- **无未来信息与证据口径**：D 日信号在 D+1 收盘结算，最早只能进入 D+2 早盘的模式判断。正式门依次检查首个样本充足的 20/60/120 交易日窗口，最低活跃日/信号数分别为 8/12、15/20、8/10。模式信号日保留已完成回放验证的 1/2/3 信号 25%/45%/50% 证据权重；模式相对同日全可执行候选池和四指数的 alpha 必须各自满足单侧 80% 下置信界大于 0 才为 `ACTIVE`，否则为 `COLD`。四指数证据缺失或样本不足为 `UNKNOWN`。
- **快速升格与冷却**：最近 5 日至少有 3 个活跃日、5 个信号，候选池/四指数 alpha 均值为正且各自正 alpha 日占多数时，模式直接升为 `ACTIVE`。正式 `ACTIVE` 若同一样本地板下任一双基准 alpha 均值转为非正，则降为 `PROVISIONAL`，不是一票否决；未满足直接升格但剔除最好日后双 alpha 仍为正的模式保留 `PROVISIONAL` 入口。所有可交易模式每日最多贡献排名第一的 1 只；`COLD/UNKNOWN` 只留 shadow。
- **近期健康传感器**：晨报和 snapshot 额外记录 `mode_fast_health`。最近至少 3 个模式日出现均值转差或多数 alpha 日转差时可提前标记 `EARLY_WARNING/DETERIORATING`，包括尚未达到 5 信号硬冷却地板、或均值仍被单个 winner 支撑的情况；该字段固定 `shadow_only`，不能改变资格、仓位或排序。
- **门内排序**：通过模式硬门后统一按 `0.50×rank_score分位 + 0.25×K分位 + 0.25×P分位` 排序；`rank_score` 中的模式置信度必须取同一可执行资金加权候选池/四指数 alpha 的保守侧重建，禁止回退理论近期收益或 `mode_history`。K/P、环境适配、小草评分和 AI 情报默认都没有恢复失效模式的权限；唯一例外是 §2a 经验证的 `kol-xiaocao` 显式模式跟随，可在同日 freeze 内恢复 `COLD` 并优先于本排序，但不得恢复 `UNKNOWN` 或绕过其他门。
- **共享实现**：`live_recommend.py`、`capture_signals.py`、`paper_record.py` 与 `research_mode_switch_replay.py` 必须调用 `strategy.mode_switch` 的同一状态机、选择器和整手分配器；不得在回放中复制一套近似逻辑。
- **AI 情报因子（paper-only P2）**：默认自动化为 `--intelligence-trade shadow`，只记录反事实。显式 `on` 时也只能在已通过资格的 ★E 内重排或移除，不能恢复 `COLD/UNKNOWN`、北交所或非 ★E 候选。关键词 `keyword_score` / 一句话舆情永不参与买入排序。
- **Agent-review 汇合**：morning 在冻结 evidence 并生成零打分 queue 后进入有上限的 rendezvous；automation agent 只可基于冻结证据写结构化 `agent_review`，不得用关键词脚本冒充判断。超时按 base picks 继续并把支持层标为 degraded，不能无限等待，也不能把 timeout 说成确定性主链失败。
- **AI hard-veto**：仅在显式 `--intelligence-trade on` 的买入路径中，认 `intelligence_evidence.HARD_VETO_TAXONOMY` 中的明确事件类型，且需模型写入 `veto_flags`、`severity` 达 high/critical、`confidence >= ai_veto_confidence`、未过短线时效或标记 ongoing。命中后 Book-B 纸面买入跳过并写 `paper_skips.jsonl` 的 `AI_HARD_VETO`；非法 event_type / 低置信 / 低严重度不生效。Evidence freeze 覆盖当天候选池和当前 open Book-B 持仓；同日缓存只在新鲜 TTL 内复用。
- **出场分阶段**（`live_monitor`）：
  - **AI_EVENT_RISK_EXIT**：持仓股票若当天结构化 `veto_flags` 命中 hard-veto，且不处于 T+1，则触发尽早卖出；仍受跌停无买盘等流动性执行约束。
  - **盘中仅执行** `HARD_STOP`（peak→now 回撤 ≥ **8%** 且无强持有理由）或流动性逃逸。
  - **普通 trailing / composite 恶化盘中只诊断**（状态列 `defer:<reason>`，alerts 记 `SELL_DEFERRED`）→ **14:45 纪律 pass 统一执行**，为限价卖出留约 12 分钟连续竞价窗口。
  - **T+1**：建仓日不可卖（`t1_blocked`，诊断用）。
  - **流动性**：触发卖出但跌停无买盘 → 记 `SELL_BLOCKED / LIMIT_DOWN_NO_BID`，**保持持仓**，不更新 cash/realized_pnl/trades。
- **收盘任务与单写者**：14:25 是独立风险预检，只立即执行盘中已获授权的 HARD_STOP / AI_EVENT_RISK_EXIT 等，不等待 14:45；14:45 是独立且唯一的 soft-exit 收盘纪律 pass。所有 paper-record / monitor / settle / repair 写者共享唯一 `paper_ledger.lock`，必须在锁内重载并提交，重叠 agent 只能观察前一写者结果，不能重复 SELL。收盘 positions/account/trades 三文件提交先持久化 `.ledger_txn/pending.json` 与目标快照；中断后下一写者幂等补完，未恢复事务由 data doctor 报 CRITICAL，禁止用半提交账本评估。
- **历史交易日验收**：`scripts/replay_paper_day.py --date YYYY-MM-DD` 只读冻结的 signal/alerts/decision-journal/trades，使用生产 `exit_policy.decide_sell_action` 重放当日已记录的 Book-B 触发/延迟特征，并核对成交 exactly-once；回执必须写在 `output/live` 之外。迁移验收可再显式传 `--execute-sandbox-twice --sandbox-dir <empty non-production dir>`：它从权威最终账本逆向恢复目标日退出前状态，只在隔离目录调用与 `live_monitor` 相同的 `paper_exit.execute_simulated_sells` 两次，要求首轮成交、次轮零新增且最终状态匹配。不得补造实时字段、成交或改写正式账本；历史强持有若缺原始 realtime detail 必须 fail-closed，不能用近似输入伪造通过。
- **强持有例外**（抑制 trailing 出场）：接力/连板 或 xcjw≥300 或 jsjl>0；近涨停（≥99.7% up_price）；成为领涨且 pct≥8% 且近日高（≥99.5%）。
- **profile**：v5 = 5 日 / dd 2%；v6 = 3 日 / dd 0.5%（更激进，需前瞻验证）。hard floor 两者均 8%。

## 4a. Book B 共同裁决与研究观测（2026-10-22）

APP 与 paper 在原 consumer 调用点共用 `book_b_workflow`，保持既有确定性选择、
KOL-before-final-selection、COLD 默认门、各自账户和整手分配适配。回执绑定原批次
canonical/raw/checkpoint 与策略 SHA，逐候选解释选择和执行限制。相同策略指纹只证明
共同选择阶段的效应相同，不证明同账户许可、手数、委托、成交或收益；不新增全局等待。

有效已发布中性政策、复用有效政策、当前请求完成、超时/缺失/风险免等分别记录。
新晨间完成证明由 decision/review 同时绑定原 `morning_request_sha256`；明确模式映射
须保存原词、精确目标、exact/conditional/unmapped、条件、当前适用性与来源，并独立
确认 `mode_mapping_reviewed`。只有 supported 且精确对应的映射能支持该新格式 v2
跟随；旧有效政策保留原消费门，但缺原请求证明不得称本请求完成。不会自动推断模式别名。

paper 原消费自动留存独立、authority=0 的各选择器前向选择证据；记录不等于组合实验
或收益。新资金组合须独立账本和 §10 协议，不能多次运行 canonical `paper_record --pick`
来伪装隔离。只读比较统一标签、披露空槽/缺证/配对分母，周复盘冻结并核对其输入。
APP 最终计划增加 `book-b-final-plan.v1`，绑定共同分配器、原裁决、账户输入和最终
订单。原Paper B保留旧候补池，独立 `app_b_control` 使用APP分配器；差异依次从来源、
政策、资金到执行解释。用户已批准 `app-b-forward-funded-v1`：10万元控制及M/open-limit/
no-KOL三项纸盘挑战，共同风险与B退出，仅前向独立账本。原业务后才登记未来模型窗口，
完整分钟证据与成交量上限决定模型数量；未知保留预留及NAV未知，不冒充APP成交。
当前APP策略参数不变；完整资金证据、逐笔研究门和§10人工晋级分别验证。
具体操作、模型假设与自然运行验收见 [Book B 统一流程](BOOK_B_WORKFLOW.md)。

### 已批准原单的 09:46 APP 仿真拆单试验（2026-11-28）

用户选择从已批准的同股 BUY 原单拆出 100 股，其余股份走通常时点。原早盘任务在第一次持久绑定前封存整单与拆后股数。每个交易日最多选一只，原单至少 200 股，含估费不超过 3,000 元，最多分配十次。09:31 前的独立研究回执须与分配身份一致。09:46 至 09:47 内原任务使用同一账户、原限价和新的资金、行情、风控与权限证据，经原生 APP 单独报单。此前的业务终局先行封存。子单未获准的 100 股留在现金。订单不明时只对账。

原单与子单各自记录委托号、成交与持仓批次。盘后对 09:31 的同价 DAY 影子记录成交机会、同量入场价差和两种实际退出路径的净差，实费待证时单列估费。前笔证券或影子仍占用资金时暂停新增分配；实际组合收盘峰谷回撤达到历史压力口径 286.09 元时暂停新增。每周审阅，十次分配后需要重新决定是否继续。变更只适用于本项目 APP 服务端仿真。常规时钟的永久变更遵循 §10。

## 4b. Book T — 趋势模拟口径（paper-only，独立生命周期）

- **建仓**：`paper_record.py --trend-only` 调 `strategy.trend_rules.generate_trend_picks`，从当前主线大类中选少量大票/中军候选，写入 `positions.jsonl` 的 `book="T"` 行；同 code 可同时有 B/T 两行，互不阻塞、互不 net。候选分为 `aligned / neutral / external`：电子、半导体、存储、光电、元器件、通信、机器人等与当前小草主线相关者优先；中性候选只作保持趋势仓位的兜底；银行/保险/证券/医药/白酒等外部旧方向是 `external`，不得作为新趋势买入。
- **吕晓彤“马车”参考信号**：Book T 生成候选时，只读 `output/live/kol_daily/publications/events.jsonl` 中已经取得 `publication_receipt`（`published / superseded`）的最新 `current` “马车”长期观点，把完整核心推荐池、来源报告/观点身份、来源时点、候选命中主题和“命中优先”的影子名次写入 Book-T 候选、成交和持仓遥测。该因子固定为 `authority=shadow_only`：**不得**改变确定性候选顺序、`aligned / neutral / external` 资格、成交、仓位、换股或退出；因此创新药等现行 `external` 方向即使命中“马车”也不能越权建仓。缺少已发布当前观点或本地账本不可用时记录 `unavailable` 并按原 Book-T 规则继续。只有通过 `research_run.py` 护栏并经 §10 证据与通知门，才可把该影子证据升级为排序或资格规则。
- **账户**：`paper_account_T.json`，默认初始资金 = 总本金 `initial_capital × TREND_BUDGET_RATIO`，只划分一次；统一 `paper_trades.jsonl` 记录 `book:"T"`。v2 与 v1 使用同一独立 T 袖子及原敞口上限，不能再把 T 账户权益乘 30%。目标预算取 T 成本权益与 T 初始本金×原敞口上限的较小值；实际新增含费金额受现金约束，存量成本占用敞口，原三个席位不扩大。成对换仓只能凭原 SELL/仓位转换证据释放现金、成本和席位。
- **v2 预算证据**：生产组合在 v1 写者之后冻结；控制成交保持原样并按原收据与成交后组合反推验证，v2 不重复引用已持有的同一控制成交。新影子成交必须同时符合主题及表达目标、现金、累计敞口与席位；不够则明确 blocked，不缩放或补造成交。
- **v2 历史预算修复**：`scripts/repair_book_t_budget.py --input <原冻结路径>` 只使用原冻结 bindings、行情与收据，在 `output/research/book_t_v2_budget_repairs/<原input hash>/` 登记可追溯修复版本。原冻结、成交、账户、仓位、收据和全局生命周期保持原样；修复文件绑定原字节、输入、生命周期与保留事件哈希。累计消费者和 soak 验证登记后解析新版本，缺失/冲突/坏哈希拒绝。修复回放使用独立 rehearsal 身份，原事件明确保留并延期，不复制作新结果；单日历史反事实可比较，但不计入自然 5/20 日验收或策略晋级证据。新交易日按新口径累积自然证明。
- **早盘故障隔离**：morning-execute 的 Book-B freeze/记账失败只停止 B 分支；同一原进程继续执行独立 Book-T 检查和成功后的可选影子消费，最终保留 B 的失败退出码。共同交易日历失败仍停止全部执行，T 仍走原行情、换仓、账户锁与事务恢复门。T 自身失败禁止输出成功控制回执和启动其影子消费；持仓未变不等于检查完成。
- **状态快照一致性**：`status.py` 的持仓数量只取 `positions.jsonl` open T 行。`paper_holdings_T.json` 只有在日期、`(code,entry_date,shares)` 身份集和 account totals 全部匹配时才有估值权；否则 `equity` 降级为 cash + open entry cost，`unrealized_pnl=N/A` 并显式给出 `stale/mismatch/missing`，禁止跨版本拼接。
- **出场 / 换股**：`live_monitor.py --book T` 和 `settle_book_t.py` 只认冻结趋势参数：`TREND_TRAIL_DD` 宽回撤；方向错配和 `TREND_REBALANCE_R` 低换手到期都不在 EOD 单边卖出。已持仓若被分类为 `external` 且过 T+1，或达到低换手 rebalance 周期，下一次 morning 只有在 `paper_record.py --trend-only` 已找到可成交替代候选时，才按 `TREND_POSTURE_MISMATCH` / `TREND_REBALANCE_R` 做成对 SELL+BUY；无替代则继续持有，避免趋势袖子空仓断档。普通排名变化不触发换仓，避免手续费和噪音换手。**不得调用** Book B 的 `strong_hold_reason` / composite 逻辑，也不得让“方向还在”这类皮层判断抑制 B 的止损。
- **流动性事实优先**：`SELL_BLOCKED / LIMIT_DOWN_NO_BID` 是执行事实；14:55 后同日同 `book+code+entry_date` 被阻卖时，`settle_book_t.py` 必须保持 open，禁止用理论收盘价补记 SELL。`data_health.blocked_sell_executions` 对违反此不变量的账本报 CRITICAL。
- **评估**：Book T 不进入 `forward_eval.py -> training_rows.parquet -> continuous_optimize.py` 的短线 per-trade A/B/C/D 口径；趋势评估只走 `trend_guards` / `trend_optimize` 的复利、回撤、换手、vs-beta 仪器。`trend_optimize.py --record` 只能把 changed verdict 写入 `kronos_screen/HYPOTHESES.jsonl`，不得改 `TREND_*` 参数。
- **命名空间**：`signal_snapshots.jsonl` 的唯一键是 `(date, code, is_live, book)`；缺 `book` 的旧行默认 B。`data_health` / `contexts` / `forward_eval` 均必须保留 book 维度，避免 B/T 同票同日被误判重复或互相覆盖。
- **v2 shadow 时间门**：stage 3 的日常稳定性验收要求 5 个连续真实交易日，stage 4 的 engineering burn-in 独立要求 20 个连续真实交易日；两者都排除 rehearsal，验证每日重评、可重放、ETF/市场 fail-closed 与正式账本零变更。5 日验收不得降低或替代 20 日门，二者在真实证据不足时均保持 `pending`，且均无策略 promotion 权限。

已证明的同订单终态不可被后续读取失败降回 UNKNOWN。旧版本残留撤单不确定标记时，可凭同 plan/order/strategy/cancel-claim、完整事件哈希链及已绑定账户的终态证据正式恢复该终态；不得用于新的 claim。

跨零点不等于 APP 当前委托已切交易日。仅正在恢复的撤单可在以下证据齐全时继续查询当前委托：原成功提示日期为前一日且订单号一致，持久精确委托时钟仍晚于今日当前时钟（排除当日重用同一编号），当前行的订单号、代码、方向、价格、数量和委托时钟全部一致，独立成交表仍通过对账。缺少任一证据或今日已到达该时钟，仍必须使用有明确日期的历史证据；不能只按旧订单号匹配。

## 5. Paper 成本估算与成交权限

### Paper B：首分钟最高价保守成本（2026-10-26 用户明确决定）

**目的**：把买入成本估得相对不利，检验策略在保守条件下能否盈利。这是有意
采用的收益检验基准，不是需要消除的“虚构滑点”。2026-06-20 的 `f7b179cf`
把较高成本解释为误差，改用 `min(VWAP, L)`；该平均成交假设没有实际订单成交
证明，也偏离本目的。后续优化必须保留此目的；改变成本口径须有新的用户明确
决定，不能因收益变差、与 APP 不一致或测试通过而自动降低估算成本。

- Paper B 新买入的 `entry_price_basis=verified_first_minute_high_cost_v1`，
  成本直接取**经过验证的首分钟真实 HIGH**。不用 VWAP、限价或 basket 将成本
  向下截断。既有入场资格、市场、basket 放弃、资金/仓位/风险限制继续检查；
  较高模型成本参与整手和含费预算。它可以高于模拟买单限价或 basket，表示
  压力成本，不能成为 APP 下单价格、成交证明或放宽交易权限的理由。
- 首分钟固定为 09:30–09:31；必须证明来源提供该完整区间的真实 HIGH。
  完整分钟 OHLCV 路径须证明时间戳代表起点还是终点及何时完成；下述专有
  累计极值夹证为另一条等价 HIGH 证明，不宣称取得整根真实分钟 OHLCV。
  `tradeTime=0931`、
  `tradeMinutes=1`、`freq=1min` 和格式正确的 OHLC **本身不证明这些语义**。
  再检查代码/交易日、唯一 bar、有限正数和自洽价格范围，保留原始 bar、
  SHA-256、请求身份、观察时间及结果。09:32:05 后读取也不能替代来源语义证明。
- **专有累计极值夹证**：原 Paper B 进程在账本锁外批量读取
  `second_line_detail_info`，保留 09:30:50–09:31 前实际收到的原始当日日高
  quote；09:31 起有界等待首条源时点已跨过边界的 quote，最后的新请求须在
  09:31:10 前发起，单请求沿用 3 秒超时。前后源时点/接收时点、代码、交易日、日内累计量额与
  未复权开盘价均须一致自洽。前后 HIGH 相等且高于已证明竞价价，则 HIGH 已
  在首分钟出现，且后读覆盖全分钟仍未超过它，故为首分钟真实 HIGH；等于竞价价
  时还须有首分钟内正成交量的原始 `each_trade` 末价达到 HIGH 的见证。
  不取采样末价最大值。前读源/接收时点均须在 [09:30,09:31)，后读二者均须
  不早于 09:31；源时点不得晚于接收或滞后超过 10 秒。最终消费仍不早于 09:32:05。
  原始 quote/请求/实际时钟/hash 与原 Automation/Thread/run、原冻结 raw hash
  和 checkpoint 一起留存并在同批次消费。后续日高不能覆盖已留存的边界证据。
- **接入故障与验收**：`minute_line` 单独不能认证 HIGH，`minute_kline/1min`
  仍被服务端拒绝。漏采、前后 HIGH 变化、错日、冲突或鉴权失败继续缺证阻断，
  不能假定高点发生时段。全阻断写 `source_blocked`，部分成交同时缺证写
  `bought_source_blocked`，保留真实成交数和失败代码；原自动化非零结束，T 独立
  继续。原终态永不重放。原始诊断及修复/自然验收状态见
  [来源诊断](reviews/2026-10-26-paper-first-minute-source.md)及
  [夹证修复](reviews/2026-10-29-paper-first-minute-repair.md)。
- 缺少 high/真实 OHLCV、分钟身份不明、重复冲突、过早读取或来源不匹配时，
  记 `FIRST_MINUTE_HIGH_UNPROVEN` 和精确原因，不补记买入。`trade` 点位最大值、
  VWAP、限价、日内最高价和事后新快照都不能冒充首分钟最高价。
- Book A 复用 B 的相同成本/手数及证据，保持退出比较配对。APP、Book T、独立
  funded 实验仍遵循各自成交规则。历史账本、收益、高点/暂停及原始回执不重算；
  跨本次切换的研究须披露不同成本版本，不把 Paper 盈利直接称为可执行 APP 收益。
- 唯一验证：`xiaocao.live.paper_entry_cost.verified_first_minute_high`；正式 B
  写者必须经 `paper_record._attach_fill_prices(conservative_entry=True)`。

### 既有限价资格模型与 Book T 成本

以下规则保留为 B 的入场资格检查及 T 的原成本模型；其中 VWAP/limit/retry
产生的价格不再决定 B 的成本。

- 初始限价 `L = min(open[D] × (1 + 0.5%), basket_price)`；开盘窗口（默认 09:30–09:31）结算后，若窗口最低价触达 `L`，**fill = min(窗口VWAP, L)**。
- 在本小节的既限价/T模型中，`basket_price` **仅为放弃线**，不能作为实际
  成交的证明。旧“虚构 ~1.9%/笔滑点”说法属于被放弃的成交模型论证，不能
  用来否定上节用户明确要求的保守成本基准。
- 窗口最低价 > `L` → 先视为初始限价未成/可能被交易所价格笼子拦截，再检查窗口最后价（实时补单代理）：若 `last <= basket_price`，按 `last` 成交并记录 `retry_realtime_after_limit_reject`；若 `last > basket_price` 或缺少可用实时价 → **SKIP**（`paper_skips.jsonl`，`LIMIT_NOT_REACHED` + `skip_detail`，**不静默丢弃**）。
- 无窗口数据 → 回退到 L（`fill_fallback`）。
- **研究证据等级**：paper 窗口、重试及 fallback 都是模型成交，不是 APP 成交证明。研究与周复盘须披露成交依据覆盖和无窗口代理占比；缺窗口/依据的模型结果不得充当已证明可执行净收益。普通回测信号价格收益、paper NAV、相同进场的 A/B 退出比较和 KOL 配对增益分别标识；不跨口径认证 alpha。
- 既有资格/T 模型实现：`paper_record._fill_price_from_window`。
- 买入重试与实时补单必须复用 `buy_guards.evaluate_buy_market_guard`；跌停、
  停牌或权威状态不可得分别记录 `LIMIT_DOWN_BUY_BLOCKED` /
  `LIMIT_DOWN_CHECK_UNAVAILABLE`，不得把缺行情当作可成交。
- **数据源单一性（OHLCV 故意不接公共源 fallback）**：止损/peak-dd 依赖的分钟线 OHLCV **只**来自专有 API（`client.minute_line`）。**MUST NOT** 把公共源（akshare/腾讯等）价格接入 live 止损路径：不同复权/时间戳/坏tick 会算出不同的 peak/dd，使 book B 与验证 next-close 口径及 API 喂的回测**静默漂移**——正是 data_health 要抓的"真的谎言"。OHLCV 不可得时应 **fail-safe（持有/跳过）**，而非用二手数据动作。公共源仅允许用于**带 provenance 标记、经对账的研究/回填工具**，且 book A/B 记账永不读 `source='public'`。
- **四指数与成熟样本完整性**：`refresh_daily_cache.py` 每日必须把上证、深成指、创业板指、中证1000、持仓、当日信号，以及上一交易日 live Book-B 信号批次一起做分钟重建，并按显式 `--date` 选择目标日。上一批信号的 D+1 日线必须在 `forward_eval` 前齐备；当天指数重建已经开始但成熟批次仍有缺口时，`data_doctor` 必须 CRITICAL 并阻断学习。`forward_eval` 的 `market_return_pct` 与 paper-vs-market 均要求四项指数齐全；任一缺失时聚合值/超额收益为 N/A，禁止把缺失当 0 或用部分指数冒充四指数均值。
- Book T 使用上述既有限价成本模型与同一专有 OHLCV 边界；`basket_price` 仍只是放弃线。
- **ETF 表达契约**：Book T v2 的 ETF 候选必须携带经校验的 `instrument_type=etf`、`lot_size`、`settlement_cycle`、买卖费率、目录交易日与 provenance；realtime/minute/daily（或 settlement）行情事实、当前交易状态和流动性状态缺失或未验证时，新开仓、主动换仓和模拟成交 **MUST** fail-closed。ETF 分钟成交价只读专有 API 的 `trade` 字段；不得回退到 `close`、股票 100 股假设或公共源。

## 6. 仓位与资金

- APP Book B（2026-09-29 用户批准）：全部账户绑定的 APP 可用资金可供小草调度，
  不预留固定人工现金额度；手工持仓保留原归属。动态策略净资产 = 已分配策略现金 +
  Book-B 自有持仓按当前 APP 价格计的退出费后价值。批次预算仍为净资产 × 50%，
  总敞口仍为净资产 × 100%，单票/模式/席位/整手/风险因子沿用原规则；实际买入含
  买费不得超过新鲜可用现金。没有固定 30,000 元的仓位或订单金额上限。
- `capital_policy.json` 绑定账户与用户批准，`capital_flows.jsonl` 在账户 writer 锁内
  保存明确批准分类的策略资金划拨证据。账户余额差额本身不是划拨：未分类差额
  保持待对账，累计盈亏为 N/A，仍按已证明可用现金执行原有提交硬上限。
  每次明确划拨按划拨前的自有 NAV 增减单位数，风险按原始本金单位净值连续追踪，
  保留高点/暂停和历史结算；正向未分类差额不能抬高风险净值，负差额保守计入。
  任何未终结自有 BUY 存在时不刷新划拨：冻结预留仍是策略现金，新鲜可用只作为
  提交硬上限，精确对账后才更新。旧 SELL 未决继续独立对账，不吸收人工股票。
- **小额观测差异（2026-10-01 用户澄清）**：不为追求精确投资收益强行平账。完整、新鲜、同账户同一时点的原生快照及原始成交/资金链已验证，且无未决计划或未证明预留时，现金观测与重放现金的绝对差额严格小于人民币 10 元，可明确标为 `cash_discrepancy_tolerated`。保留原始差额、估计费用和累计盈亏未知，不补造费用、资本、成交或调整分录。执行现金及风险净值使用已证明可用资金与账本现金的保守较小值；正向未分类差额不能抬高本金、高点或预算。按完整差额判断，不拆分多笔绕过阈值；已批准但未入账的资本事项不自动记账或冲抵。未知订单、漏/重复成交、过期/坏快照、坏账链、最新应结算日缺失和暂停锁存仍按原风险门守护，容忍小额差异不授予它们通过权。
- APP Book B 的金融分录 SSOT 是 `book_b_live_execution/accounting.sqlite3`：复用
  原成交/intent/ownership/划拨验证和同账户 writer 锁，以分为单位事务提交平衡分录、
  唯一来源键和不可变 hash-chain。JSON/JSONL 继续保存原始订单与证据，不另建成交写者。
  期初资本基准仍是历史策略 30,000；累计净投入 = 期初基准 + 明确净划拨，盈利再投入
  不增加本金。标记净值 = 策略现金 + 当前自有市值；现金对账闭合时，累计盈亏 =
  标记净值 − 累计净投入 = 已实现盈亏 + 浮动盈亏。买费计入持仓成本，部分卖出按
  平均含费成本分摊，最终卖出消耗剩余分；旧 `realized_cash_delta` 仅兼容现金变动。
  预计退出费后净值仍供原分配/风险使用，预计未来卖费独立展示，不能提前列作已发生亏损。
  成交费用旧分录中的 `estimated_plan_rate` 仅作暂估，不能确认最终净利润或正式结算。
  实际费用按同账户原生明细关联交易日期、委托、方向、代码和全部自有成交；明确
  佣金、税费等分项及净现金等式后，追加费用证明和差额分录，重算买入含费成本、
  部分卖出平均成本及最终剩余分。更正须引用原费用证明，不改原成交/分录/资金链。
  缺实际费用时分别输出暂计收益与最终收益 N/A，逐委托列待核项；现金相等或小额
  容差也不能代替费用证明。预算及未来退出费仍可估算，不改变资金/风险授权。
  额外费用、分红/利息须有账户绑定的明细和归属证明，不从余额推断。当前 APP port
  尚未采集逐笔费用/资金流水，缺证如实保留。当前决策/结算要求最新来源 head，历史 allocation 继续核验
  原引用的不可变分录前缀。查询、明细与备份见 `docs/BOOK_B_ACCOUNTING.md`。
- 当前观测和明确划拨必须不早于已入账资金事实的证明时点，拒绝须发生在追加划拨前。
  未决 BUY 的现金预留未证明时不能用重放余额声称现金已闭合，累计收益保持 N/A。
  仅存在无 submit/broker/cancel claim、无链不确定性且零成交的 planned/validated/
  prepared 意图时，仍可取 APP 可用与已证明账本现金的较小者形成保守风险标记；
  会计状态继续 pending，总盈亏 N/A。可能已有效果的预留不能当损失扣除，也
  不因此刷新本金。缺当前标记不再产生无关的 proven-sell-gap 级联错误。
  资金分录更正以同账户原生证明追加唯一、等额反向冲正，保留原记录；不反写成交证据。
  仅保护性监控可将 SQLite 存储故障降级为会计不可用，现金/NAV/收益为 N/A，
  仍凭独立账户、自有成交、当前数量、T+1、市场/策略和 exact-once 证明执行合法 SELL；
  BUY/结算继续失败关闭，原始事实校验失败不降级。卖出后的会计/风险读回故障不能
  丢失已证明的订单与成交回执。
- 签名动态授权绑定上述账户/政策；BUY 每个提交阶段须具备 60 秒内原生账户、
  精确 plan/hash 与含费可用现金证明，SELL 须证明自有数量与当前可卖数量。
  撤单仍须原委托映射和独立原生精确撤单核验。整批现金证明扣除已消费预留，
  不重复使用；填单后不导航刷新资金，过期证明拒绝提交。旧签名授权保留原有限额。
- paper A/B/T 的本金、现金与收益曲线保持独立；paper B 的批次/敞口基数仍为
  自己的已结算净资产，APP 资金划拨不能进入 paper 账本。
- 阶段一执行计划必须携带由 `strategy.mode_switch.plan_board_lot_orders` 生成或
  校验的 allocation proof：APP 动态策略 NAV 和精确资金划拨 head 是当前基数，
  历史 proof 的基数与资金 head 不变，同时验证 50% 批次、100% 总敞口、可用现金、最多三席、每模式一只、
  单票 50% 和整手数量；proof 缺失或不匹配即拒绝。不得以冻结行自报的手数/金额
  绕过该分配器。
- 存在至少一个 `ACTIVE` 候选时，批次目标总仓位固定 50%：1 只为 50%，2 只各 25%，3 只各约 16.7%；`ACTIVE + PROVISIONAL` 时先给临时模式约 16.7%，余量给 ACTIVE。仅 `PROVISIONAL` 时每只约 16.7%，空槽不重分配。每模式每日最多 1 只，单票上限 50%，整 100 股，单边费率 1bp；联合分配器先最大化可表达的不同模式数，再看排序、目标偏差和资金利用率。
- 被 quality-governor 过滤的 slot **留现金、不再分配**（保守）。
- Book T 默认从总本金以 `TREND_BUDGET_RATIO=30%` 划出独立 T 账户，原总敞口上限默认 T 初始本金的 100%；目标 `TREND_TOP_M=3` 个 slot；这只是 paper 仪器参数，不是已验证 alpha。Book T 的目标是“趋势袖子尽量保持仓位”，不是每日追排名；换股要有主线错配或 rebalance 到期证据，并记录估算往返手续费。

## 7. Quality Governor（默认 shadow）

- `primary_score`（按 mode）：起爆→`jssb`；接力→`xcjw + 0.5·max(jsjl,0)`；N字/孕线低吸→`xcjw + 0.6·cjs`；其余低吸→`xcjw + 0.8·cjs`。
- 阈值 `PRIMARY_THRESHOLD = 150`；`primary < 150` → `weak_primary`。`p_score ≤ -2` → `p_tail_warning`（仅警告）。
- 模式：`off`（忽略）/ `shadow`（默认，仅审计 `quality_governor_audit.jsonl`，不拦截）/ `on`（弱 slot 留现金）。唯一实现 `quality_governor.py`。

## 8. Kill-switch（性能型，唯一部署控制）

- 依据 book A 近 5 个出场日累计收益：`< -3%` → book B deploy **减半**；`< -5%` → book B **停买**。
- **传感器常活**：book A 记账与数据采集**永不**因 kill-switch 停止。唯一实现 `paper_record._kill_switch_factor`。
- 指数/regime deploy gate 已回测全败 train+test 一致性（`backtest_deploy_gate.py`），故**不接任何指数 regime gate**；性能 kill-switch 是唯一 deploy 控制。
- **短线模式辅助指标无准入权限**：state/regime fitness、前日结构及生态代理只保留为 `shadow_ranking_only` 遥测，不能放宽或收紧模式近期收益阈值，也不能把证据不足或失效模式提升为临时可交易。2026-07-10 的 `N字低吸`、`接力低弱转1` 灰区机制确认均为 `REJECTED`；未完成 as-of 历史面板和 OOS 的真实生态指标统一记为 `UNTESTED`。唯一运行实现是 `strategy.adaptive` 写出 `adaptive_regime_fitness` 与 `adaptive_auxiliary_authority`，但 `adaptive_active` 只读滚动收益证据。
- Book T 不新增第二部署闸；它独立 paper 运行，用 trend_guards 评估，不反向改动 Book B。

## 9. Keychain-backed 两条件资金动作边界（real-capital）

- **paper / sensor / research / simulation 永远放行**（research 永不被资金门阻塞，传感器永不停）。
- **real_capital 必须同时**：
  1. 固定 macOS Keychain 项 `xiaocao.live.capital.toggle` / account `runtime` 的值严格为 `true`；
  2. 签名授权 `output/live/live_authorization.json`（HMAC 对固定 Keychain 项 `xiaocao.live.capital.signing` / account `runtime` 校验）。授权**带 scope（max_notional / side / code 白名单）与到期**。
- 09:00 runner 先做无敏感信息 preflight，并在每个 submit-capable 资金门重新现读两项 Keychain runtime material；只把兼容映射作为函数参数传给 `safety.py`，不得写入 `os.environ`、argv、日志、回执、takeover capsule 或任何落盘证据。Keychain 可读本身不是订单授权；仍必须有同一密钥验证通过且未过期、未越权的授权文件。
- 两个 Keychain 项与 HMAC 授权都属于同一 macOS 登录主体，因此这是用户明确批准的**同主体运行门**，不是两个安全主体的密码学隔离；不得再声称“agent 从技术上绝对无法自签”。交互命令 `scripts/configure_live_capital_keychain.py` 用于创建/启用固定 runtime 项，`scripts/authorize_live.py` 用于铸造 scoped authorization；09:00 Automation 的运行契约禁止调用两者、创建/旋转密钥或铸权。
- 任一缺失/签名被篡改（含非 ASCII 签名）/过期/越权/**或越权属性缺省**（如限定 max_notional 却未指定 notional、限定 side/code 却为 None）→ **硬拒**（fail-closed）。
- 审计：real_capital **ALLOW 必须可持久审计**——若审计写失败则转为 DENY（不下不可审计的真实单）；DENY/always-allowed 行为 best-effort（审计永不让交易回路崩溃）。`require_capital_action` 拒绝时**只**抛 `CapitalActionDenied`。
- 唯一实现 `src/xiaocao/live/safety.py`；真实下单 **MUST** 经 `require_capital_action(...)`，仅在 ALLOW 时下单。
- **现状**：阶段一执行缝已在任何 broker adapter 之前调用
  `require_capital_action(...)`；独立 09:00 Automation 只启动隔离 live seam，
  不改变 09:25 模拟任务。Founder `native-app` 只有在 App/account、三张行表与
  同次 positions 五字段资金摘要、表单和
  本地对账均成立时才动态暴露 `supports_submit=true`；OpenCLI 不参与该 route。
  最终 run receipt 必须持久化 `website_authentication.status=not_used`、native
  PassGuard/Keychain 恢复证据和新委托 delta；submit 只有在唯一新增 order-id 映射完整时
  才能 ACK，歧义一律 UNKNOWN/no-retry；
  底层执行器允许 BUY 在
  `09:25–11:30` 或 `13:00–14:57` 提交（09:25–09:30为柜台排队），SELL仍须连续竞价，午休、收盘集合竞价和盘后继续硬阻断；每个
  新 plan 在持久化 intent 前必须从专有 API 刷新并绑定同日交易状态、现价、跌停价
  和时间戳；普通 live
  BUY 在连续竞价阶段报价不超过60秒，SELL沿用原15分钟上限。北京时间
  09:25（含）至09:30（不含）的柜台排队阶段，允许使用同日09:25起已形成且不晚于
  当前时刻的集合竞价报价，不因成交时间戳停在09:25而套用60秒过期门；09:25之前、
  异日、未来或缺失的报价不因此放行。09:30起恢复连续竞价时效检查。BUY在提交
  claim 前仍核验真实日期、交易状态、现价、权威跌停价、basket及全部账户/资本/订单门。
  同一冻结计划的恢复按§1b持续推进，09:30不再是准备截止。不得改变冻结选股、allocation、初始限价、
  资金门或 exact-once；恢复已有 intent 仍只对账，不重新刷新经济字段或提交。
  exact-order 撤单已实现并实盘验收；自动补单仍禁用；App 重启后的 CAPTCHA 按独立慢恢复证据判定。

## 10. 快速探索期的自动迭代 / 升级策略（agent 皮层）

- **只上报真实异常**：脚本失败、缺预期输出、`候选股 NONE`、缺 paper-record 输出、对账 MISMATCH、`HARD_STOP` 触发、现金不足、可疑数据、**③ 策略飞轮 `blocked`**（有 PASS 裁决待应用却无 actuator——验证过的 edge 闲置）。
- **探索期目标**：当前无 real-capital；核心目标是提升收益率和验证效率。weekly deep review 可以在 paper/simulation/research/tooling 范围内自动改代码/参数并提交，但任何改动都必须有明确归因证据，不能想当然。
- **自动改动硬门槛：`evidence_bundle` + 策略协议门**。没有完整 `evidence_bundle` 的事项只能 `PROPOSAL_ONLY`，不得 `AUTO_APPLIED`。策略收益类改动还必须提供 `protocol_id` 和 `research_manifest`，且 protocol 必须登记在 `reference/experience/research_protocols.yaml`，manifest 必须包含输入 hash、guard 参数、verdict、git 状态和 diagnostics。工具/观测类改动不要求 research manifest。每个 bundle 必须写清：
  `problem_observed`、`attribution`、`evidence_artifact`、`baseline_vs_variant`、
  `overfit_check`、`change_scope`、`rollback`。
- **AUTO_APPLIED 候选格式**：weekly finalize 必须收到至少一个 auto-apply candidate（plan 内或 `--auto-apply-candidate` JSON/JSONL），字段包括 `id`、`title`、`source`、`recommended_change`、`evidence_bundle`；策略收益类还需要 `change_type`（如 `paper_strategy`）、`protocol_id`、`research_manifest`。脚本会校验 source 是否属于固定输入清单、bundle 是否完整、protocol 是否存在、manifest 是否满足 protocol、validation 是否不含失败标记；校验失败不得提交为 `AUTO_APPLIED`。
- **固定输入清单**：自动改动只能来自 weekly plan 的固定输入：`flywheel_selfcheck.py`、`flywheel_sweep.py --json --top 30`、`distill_action_log.jsonl`、`kronos_screen/HYPOTHESES.jsonl`、`output/research/*`、`output/research/runs/*/manifest.json`、`reference/experience/research_protocols.yaml`、`pnl_decompose.csv`、`paper_vs_market_*.md`、`posture_calibration.jsonl`、`exit_calibration.jsonl`、`git status --porcelain`。固定输入之外的发现一律写 proposal 等用户确认。
- **允许自动改**：paper/simulation 策略参数、emitted modes、Book B/T 模拟策略、研究脚本、报告字段、cohort 规则、模型配置、蒸馏/action-log/schema/observability 工具。策略收益类改动必须有 PASS / fill-aware PASS / baseline-vs-variant 明确改善，并说明不过拟合证据；工具类改动必须能归因到具体审计/验证缺口。
- **APP 服务端仿真修复权限**：经过根因分析和受影响行为验证的执行、策略、
  安全门及永久参数变更可自动提交；策略收益改动仍需点时输入、费用、回撤、
  样本外、失败样本、研究 verdict 与回滚证据。计划外证据先纳入 hash-bound
  输入再应用；账户历史、成交账本和原始数据真相源不得手工改写。未来真实
  资金仍须第 9 节双钥匙授权。
- **企微变更通知**：策略选择、资金权限、永久参数或安全门放宽在提交/启用时
  明确发送变更、证据、验证、影响与回滚到交易企微，不等待人工回复。未送达
  不挡已验证的当前 APP 仿真行为，但通知必须持久排队；后续每次任务明确
  报告待发项、尝试修复通道并重送，修复后立即补发。Relay 接受是送达
  证据，不等于已读或批准。
- **dirty-file 边界**：weekly 开始时记录 `git status --porcelain`。运行前已 dirty 的文件不得自动修改；若证据明确指向该文件，周报第一屏写 `NEEDS_HUMAN_CONFIRMATION`，创建 `.scratch/weekly-deep-review/...` proposal，等待用户明确确认。
- **可复现周度比较**：plan 固定实际输入内容、hash、窗口及覆盖质量。多方案比较与假设裁决必须引用可核验运行、样本外、费用、资金/点时和成交证据，输出成立/不成立/证据不足及下一步证伪条件；没有数据不得编出零收益或完成试验。A/B 退出配对不能代表 no-KOL/current/challenger 增益。新探索仅作为有 owner、验收及回滚的候选，不因此升级策略。历史区间收益须来自日期绑定的首尾 NAV 和明确资金口径，后续平仓不能污染旧窗口。
- **提交与审计**：weekly finalize 写 `output/live/weekly_review_YYYY-MM-DD.md`、追加 `output/live/flywheel_change_ledger.jsonl`、只 stage allowlist 文件并直接提交当前分支。`AUTO_APPLIED` 和 `PROPOSAL_ONLY` 都可以 commit；commit body 必须列 validation、报告路径、rollback。不得 `git add -A`。
- **非异常（正常）**：`SELL_DEFERRED`（盘中只诊断）、`T+1_blocked`、非交易日 skip、book A 单独结算、Book T 无候选/无到期结算、**③ 策略飞轮 `open`**（无 PASS 可应用，策略正确地冻结，无需动作）。
- EOD 是**盘后审计**，非新多空判断：强调执行纪律、A/B 证据、数据采集健康、账户一致性、未决风险。

## 11. 契约不变量（可执行回归 → `tests/test_operating_contract.py`）

- [x] paper/sensor/research 永远放行；unknown kind 默认拒。
- [x] real_capital 缺任一 Keychain runtime 项 / 授权文件 / 签名篡改 / 过期 / 非有限或非正金额 / 越权 / 超额 → 拒；两条件 in-scope → 放行；每个决定入审计；敏感值不进环境、参数或回执。
- [x] `require_capital_action` 拒时抛 `CapitalActionDenied`。
- [x] B 的资格/T 的模型价格遵守 basket 放弃线；B/A 成本另取已验证首分钟最高价，不受价格折减，缺证不记买入。
- [x] book A/B fixture 回放：同组 picks 过 A/B，realized 差 **完全等于出场口径差**（逐仓可归因，无记账漂移）；无 stop 触发时 book A == book B（消灭 iteration-7 的 -4,191 漂移）。`tests/test_operating_contract.py::test_ab_replay_*`
- [x] Book T snapshot/account/monitor key 均带 `book` 命名空间；B/T 同票同日不互相覆盖；T 宽止损不调用短线 strong-hold/composite。
- [x] Book B 与历史回放共用 `strategy.mode_switch`；D-1 outcome 不进入 D 日早盘状态；`COLD/UNKNOWN/BJSE` 无成交权限；`--notional` 不能绕过 3 席位、每模式 1 只和批次 50% 上限。
- [x] 模式证据保留 25%/45%/50% 验证权重；`ACTIVE` 同时通过候选池和四指数证据，近期双基准均值与多数日转正可直接升格，任一均值转负只冷却到 `PROVISIONAL`。
- [x] 独立 09:00 Book-B live morning 与 09:25 模拟任务隔离；唯一写路由为 account-bound `native-app`，OpenCLI 不参与 native 登录/查询/交易；09:25起允许柜台排队提交，整批目标09:28前、最迟09:30前；09:25–09:30紧急修复与必要补读优先，原计划恢复仍通过交易时段与专有实时market guard；无 claim 的本地 prepare 修复只允许一次 plan-hash-bound 行情 sidecar 并先执行 basket 放弃线；不读写模拟成交或 canonical paper ledger；submit 前零 exact-tuple baseline，submit 后只认唯一新增 order-id，歧义保持 UNKNOWN/reconcile-only/no-retry；exact-order 撤单已实盘验收，自动补单禁用，App 重启 CAPTCHA 保持独立慢恢复。
- [x] allocation proof 复用 `mode_switch.plan_board_lot_orders`，以滚动结算 NAV 验证批次/敞口/现金/slot 上限；ownership evidence 不得替代 canonical paper ledger。
- [x] Book-B 实盘 owned-lot / 三表+positions 资金摘要 / 日间退出 / SELL intent / EOD settlement 已形成独立生命周期；纸盘 writer 不参与，成交执行仍由 native `TradingExecution` 端口独占。
- [x] 同一 logical account 由 account-level writer lock 串行推进；异常写入 durable takeover capsule，WeCom pending incident 可重试且已送达事件幂等。
- [ ] （后续）settle_book_a 只用 next_close 且幂等；decompose_pnl 三项金额求和 = account realized_pnl（容差=取整）。

## 12. 修订记录

| 版本 | 日期 | 说明 |
|------|------|------|
| 4.67 | 2026-12-15 | 用户批准独立 A/B/C KOL 风险影子账本；绑定原时点 live revisions、模型判断与实际成交，盘后未来盲重放不承诺真实延迟，B 否决新买、C 半仓且不替补，持续序列/时钟敏感性/盈利反例分开。 |
| 4.66 | 2026-12-15 | 用户批准在 APP/Paper 保护完成后，以当日五分钟 live 快照做私有 authority=0 盘中观察；两账检查点、到期和合法后续消费者均 fail-closed，不新增政策、计划、交易、账本或通知权限。 |
| 4.65 | 2026-12-07 | 用户明确KOL五项决策价值及分析者风险预算归属；新增可独立复核的analyst_judgment，按实际效果约束未解条件，保留旧模板、来源/请求、候选/资金及执行门。 |
| 4.64 | 2026-11-13 | 早间KOL提前06:30执行已发布来源准备，来源采集保留07:30；实际5分钟派发、30分钟综合与15分钟独立审核受原09:20约束。新增原进程阶段证据、源变更检查点、故障隔离及精确worker终态，保留晚间/旧请求/交易门与单写者。 |
| 4.63 | 2026-11-13 | 修复早晚来源准备被长采集串行拖迟；派发前验证次晨有效期，新条件优先v2在不延长原截止下接受有效迟到准备，完整语义相同的审计漂移不重复综合。Paper shadow移出业务依赖，零候选免价格等待；业务、支持、研究与会计证明分开。 |
| 4.62 | 2026-11-11 | DAY 失效释放绑定原 submit claim 的首次 CLAIMED 原生回执，避免后续原生对账失败覆盖 template 而制造提交路径证明；旧 v2 保留历史读回，当前证明补充 submit_origin_bound。 |
| 4.61 | 2026-11-11 | 普通原生 DAY 委托跨交易日释放未成交部分的未来现金占用；潜在历史持仓按完整当前持仓扣除自有股数后约束，多笔旧单共用数量上界。保留原 UNKNOWN、claim、同代码门与会计待核，v1 隔离证明精确兼容。 |
| 4.60 | 2026-11-11 | 修复共享准备被历史提醒送达未决全局阻断；已发布来源独立核验后继续authority=0准备，旧通知claim/对账/ACK不变。早晚owner必须分别记录准备是否启动、复用/接受或精确受阻原因，原观点有效期与09:20完成要求保留。 |
| 4.59 | 2026-11-05 | 用户确认条件优先：盘前独立审核可执行语义，早盘仅核事实并复核具体草案；新语义/来源变化/缺证立即降级，不派新current模型。新请求最多120秒且硬09:27:30，旧预算不延长；正常来源核验/发布/消费与黄金窗口独立验收。 |
| 4.58 | 2026-11-03 | 小草前夜及近几天判断由独立来源 owner 提前综合并共享给 APP/推荐/Paper；保留跨日来源、条件/反证、原有效期及各消费者采用/当前政策，早盘不重做完整综合。分开实测准备与 ACTIVE 历史推荐链路，不以工程影响冒充收益。 |
| 4.57 | 2026-11-03 | Paper 复用 APP 独立封存的共享条件准备，采用回执保留双方身份及来源/规则验证；可选单向依赖、无任务互等，最终账户政策仍独立。推荐预唤醒提前至09:10，行情门09:25:01不变。 |
| 4.56 | 2026-11-02 | 按用户授权新增原冻结池内模式/赛道/候选偏好、精确批次 v3、无变化时待审核草案装配及 daily morning 独立预览；离线分别验证性能、选择与未证实收益边界。 |
| 4.55 | 2026-11-02 | 修复 KOL 准备/发布的全库历史补读与重复逐记录回读；保留全量 writer 语义与精确当前 manifest 证明，准备前检查已知发布依赖，不扩大策略或执行权限。 |
| 4.54 | 2026-10-30 | 明确当天交易优先、遗留问题按当前经济影响隔离、盘前处置与恢复职责、日/周因果复盘及下一交易窗口验收；规则更新不冒称运行代码已修复，不回放已终态日期。 |
| 4.53 | 2026-10-29 | 原晨间根因修复：Paper首分钟来源接受/故障终态，APP morning专属权限过滤、会话读恢复/摘要解析、同源批量取价/缺失缓存重试、KOL快照和交接、通知本地收敛、稀疏Paper独立覆盖及前置身份校验。 |
| 4.52 | 2026-10-29 | 用户确认 APP 科创板权限不足：新 BUY 选席位前排除并按原冻结排序检查合格候选；保留策略/风险门、原单与 Paper/已登记模型协议，独立记录账户权限归因。 |
| 4.51 | 2026-10-26 | 用户明确恢复 Paper B 首分钟真实最高价保守成本，保存验证证据；Book A 同价，禁止将保守性当误差优化，历史账本与 APP/T/独立实验保持原口径。 |
| 4.50 | 2026-10-23 | 用户允许午休APP工程测试：北京时间工作日11:30（含）至13:00（不含）开放；13:00起停止新测试操作，保留原锁、逐次检查和同批次收尾。 |
| 4.49 | 2026-10-23 | 用户批准KOL盘前条件准备与开盘增量复核：完整覆盖/独立接受、引用预备和相关性组装；保留原政策发布、COLD及所有交易门，paper预唤醒提前至09:10。 |
| 4.48 | 2026-10-22 | 用户批准统一APP B落地：共同最终计划/分配、独立sellable_only与原owner有界SELL终态回读；前向资金控制和三个挑战、APP生命周期/费用/资金报告，保留E/COLD/B退出及晋级门。 |
| 4.47 | 2026-10-22 | 用户要求 APP 短线沉淀统一操作流程；共同裁决解释、模式映射与本请求完成证明，独立 paper 选择研究与周复盘。保留 COLD/账户/执行门及独立账本，不将选择记录冒充资金收益。 |
| 4.46 | 2026-10-21 | 用户批准修复盘后旧单确认无收口、回执身份导致重复告警及首错遮盖。证据完备的后续独立清仓关闭经济核对任务，保留原UNKNOWN/同代码BUY/费用现金门；每次新快照重新评估，汇总全部待核，静默未变化历史与会计缺口，仅对当前风险或具体用户动作通知。 |
| 4.45 | 2026-10-21 | 用户要求常规历史未决留在内部对账，黄金窗口后由原任务核对；晨间通知保留本次交易结果、实际受阻原因和具体用户动作，保留历史状态及原配送 claim。 |
| 4.43 | 2026-10-19 | 用户批准当天证券池与新鲜有效目录取交集，目录外代码留证剔除；目录/有效候选缺证仍受阻，历史不受当前目录筛选；复用60秒内已证明完整版本，修正缺口及未检查价格状态。 |
| 4.42 | 2026-10-15 | 用户纠正09:25–09:30固定竞价报价被60秒门误判：同日09:25起且不晚于当前的报价在该阶段可用；09:30起恢复连续竞价时效，其他市场/资本/精确一次门及历史终态不变。 |
| 4.41 | 2026-10-14 | 用户批准阶段清单、全量 KOL 输入预加载及立即最终评审、成功边界回执、同批 APP 检查合并；恢复 finish 先证就绪，原 owner 有界等待精确成交并通知已知订单，不放宽资金/风险/UNKNOWN。 |
| 4.40 | 2026-10-12 | 用户批准完整当前证据支持独立BUY而不受最新结算缺日单独阻断；未分类现金仅作保守净值下界，不制造经济暂停或高点；错误锁存追加证据纠正。会话故障一次重建及有界验证码登录；晨间行为源码隔离、历史K/P预备与支持后置。 |
| 4.39 | 2026-10-12 | 用户要求旧 SELL 历史对账移到开盘批次之后；独立 BUY 消费新鲜可用现金/自有标记，保留同股禁买、旧 UNKNOWN、当前 BUY/SELL 与 EOD 门。只读 review_account 零副作用失败可原 owner 一次续跑，派生回执不可链式续跑。 |
| 4.38 | 2026-10-10 | 用户确认独立 T 袖子同预算修复；取消 v2 重复 30% 切分，校验存量/换仓/现金，新增不可变历史修复版本并隔离自然验收。 |
| 4.37 | 2026-10-09 | 家庭长桥 API 缺失首观测归零、第二观测归档；消费者仅认可完整回执覆盖且零数量/金额的待归档行，保持账户、版本、来源及时效校验。 |
| 4.36 | 2026-10-08 | EOD 对新鲜零成交旧 SELL 仍执行精确对账，保留未终态回执与严格结算门；晨间原有证明复用规则不变。 |
| 4.35 | 2026-10-08 | 历史查询要求同捕获日期范围和分页完整性证明，缺失明确 UNKNOWN；当前观测与历史事件引用分离，保留原订单与结算保护。 |
| 4.34 | 2026-10-08 | 同日原任务可一次性接回无副作用 preflight 失败，绑定原归档、绝对准备截止时点和 claim；终态不重放，复用精确新鲜旧 SELL 零成交证明且保留 UNKNOWN 与同代码买入门。 |
| 4.33 | 2026-10-01 | 小额资金观测差异可保守容忍，不强行平账；保留原订单/账链/快照风险门。修复 paper 工具点时与坏数据边界，强化真实进程终态、可回溯运行证据与可复现周度研究比较。合并既有晨间及盘中交易日历前置门：非交易日退出、未知日历在 APP 前失败关闭；启动、ready 和可恢复问题记本地，结果合并去重，保留明确用户动作和 09:30 未决通知及配送证据。 |
| 4.32 | 2026-09-30 | 晨间原 capture 完整 checkpoint、原子执行包、APP/纸面共享验证与唯一同内容恢复；情报支持层后置并保留显式 on 的新 veto；限定运行身份、无副作用 BUY 意图保守风险标记和提交前60秒行情复核。 |
| 4.31 | 2026-09-29 | 生产审查修复较新资金事实/较早快照混用与会计存储阻断保护性 SELL；预留现金待证、补齐明细来源并允许有证明的唯一资金冲正，保留成交权限与原始事实门。 |
| 4.30 | 2026-09-29 | 用户批准复用原证据与锁建立 SQLite 金融分录和累计明细；现金差额不自动成为本金，区分含费成本、已实现/浮动盈亏、标记与预计清算净值，保留原风险和订单权限。 |
| 4.29 | 2026-09-29 | 用户批准以全部 APP 可用资金为买入硬上限，原比例按动态策略净资产计算；独立资金划拨/单位净值保留历史盈亏和回撤暂停，签名动态授权绑定账户与原生含费证明，paper 不混账。 |
| 4.28 | 2026-09-29 | 原生批次及填单前核验账户绑定对话框，按控件与主窗口几何区分 macOS 标题栏；明确未进入密码动作的失败可修复重检，可能确认仍禁止重放。 |
| 4.27 | 2026-09-28 | 按 EOD 用户契约恢复所有 durable plan 终态后才结算；跨日自有 SELL 不全局抑制稀疏监控，旧单与当前交易继续分别验证。 |
| 4.26 | 2026-09-28 | 可修复晨间依赖在原进程事件等待、09:24边界核验并共用原准备预算；解锁不明跨进程保护，已知登录通知前置处理，企微配送证据即时输出。 |
| 4.25 | 2026-09-27 | 早盘新 BUY 可用已证明自有成交重放和当日 APP 持仓形成保守当前基准；前日零成交旧 SELL 在原 lot 后续独立清空时不全局阻断其他代码，同股新 BUY 仍阻断，旧单维持精确对账。 |
| 4.24 | 2026-09-27 | 交易窗口优先、真实前置依赖与 Python/多模态恢复；当前 APP 可卖支持跨日新 SELL 并保留旧单对账；APP 仿真高影响自动变更保留研究证据门和企微持久通知。 |
| 4.23 | 2026-09-27 | 当前 KOL 当下判断与周度语义挑战改用 GPT-6 Sol xhigh；早盘 Automation 主模型统一改用 GPT-6 Sol，历史 Astra 回执保持原样。 |
| 4.22 | 2026-09-21 | 移除 KOL 短线投影的固定 16 条上限及强制项溢出分支；所有满足同一显式短线有效性与可操作性标准的观点全部进入，排序不改变集合成员。 |
| 4.21 | 2026-09-21 | KOL 运行投影从全部 current/uncertain 收敛为 writer 显式分类的短线可操作子集；排除 uncertain/未分类/非短线，固定 16 条预算，强制项溢出 fail-closed，历史分类由精确 hash-bound manifest 交回 remote writer。 |
| 4.20 | 2026-09-17 | 拆分来源准备/当前判断、提前条件草稿与上午缓存期限；紧凑运行通知；全新BUY只查本批必要证据，移除重复填单和撤单预检，完整对账后置；混合成交/跳过按终态汇总。 |
| 4.19 | 2026-09-17 | 日间 KOL 职责收敛：remote writer 独占新/变更正文完整阅读与来源层独立复核；09:00、09:25及 sparse 只复用准备包并复核 runtime 当前映射；opening、14:25、14:55 不启动语义工作，EOD 仅做回执/hash 链路审计。缺包回确定性基线，不以重复全文分析延长交易任务。 |
| 4.18 | 2026-09-16 | 批次级原生检查与资金风险预留，成功通知唯一合同号柜台ACK，成交延后核实；账户/APP锁与60秒限时缓存，异常停止剩余新增写，分阶段完整计时。 |
| 4.17 | 2026-09-16 | 用户确认09:25后柜台可排队，整批理想09:28前、最迟09:30前提交；前置语义判断与账户输入，缩短早盘支持层等待，整批账户锁内先收单后对账，保留UNKNOWN不重发；同步混合严格成交行与有界零格OCR语义。 |
| 4.16 | 2026-09-15 | 按用户要求将早期APP保活改为初次就绪后静默至09:24，再恢复会话检查及30秒心跳；不改变冻结、提交或执行门。 |
| 4.15 | 2026-09-15 | KOL来源准备改为逐对象持久化交接；区分缓存补验与语义重分析，按开盘窗口检查历史有效期；09:00认证预检收窄为单次读取，保留当前交易复核。 |
| 4.14 | 2026-09-14 | Book B 提前09:00准备，延长冻结等待并提前行情认证检查；remote writer交付独立复核的零权限来源准备包，09:25只做当前适配。 |
| 4.13 | 2026-09-14 | 隔离早盘 B/T 分支失败：B 冻结或记账失败后仍检查 T，最终保留失败状态，按独立回执报告结果。 |
| 4.12 | 2026-09-12 | APP 会话跨查询/提交、线程/进程/checkouts 串行；按实测未成交 BUY 冻结识别资金摘要，保留精确资产等式、可用资金和订单证据，不补造成交、不扩大 allocation。 |
| 4.10 | 2026-09-12 | 按用户最新要求撤回09:28:30提醒与09:30自动跳过，黄金五分钟紧急代码修复/精确KOL补读优先；保留早启动、原计划恢复、回执、来源准备和原策略；新增无损KOL阅读文件与缺失来源定位。 |
| 4.11 | 2026-09-12 | 未提交BUY不阻塞已有持仓保护，保留claim/SELL/资金预留/结算边界；AX清空增加可读性、延迟回填与残留校验，普通清空和解锁就绪采用短等待与3秒轮询预算。 |
| 4.9 | 2026-09-12 | Book B 提前09:15准备；09:28:30仅提醒，09:30未完成必要判断和prepare即跳过，不自动盘中补买；正式原计划恢复/对账/本地关闭、历史运行回执、来源观察与有效KOL复用；当前执行仓位不变，领域历史提案移入研究归档。 |
| 4.8 | 2026-09-12 | 简化验证与复盘：删除文案/版本/模型/篇幅机械断言，保留能检出实际错误的行为与部署检查；按变更影响选择回归，取消文档改动全套交易测试及固定假设数量/复盘格式要求。 |
| 4.7 | 2026-09-12 | 登记用户说明的本地数字模拟与 APP 服务端仿真分级；保留正式执行纪律、独立账本及既有运行门。故障恢复改为 AX/项目代码紧急修复、最小必要验证、同计划窄恢复及终态回读优先，随后根因修复与完整回归；界面仅辅助诊断。 |
| 4.6 | 2026-09-08 | 按用户授权移除 KOL `current_checks` 的固定 15 分钟 TTL：语义有效性只由最长 24 小时的显式 `valid_until`、新来源与自然语言失效条件控制；交易消费端继续独立刷新行情、账户、lot/T+1、流动性与资金安全事实，避免 sparse 间隔天然触发重复 Astra 全量复核。 |
| 4.3 | 2026-09-07 | 修正方正 native 同日 BUY 后的资金语义：三表 account snapshot 在同一成交表证明正数量 BUY、可用资金与证券市值精确闭合且可取<=可用<余额时，允许只读 lifecycle 使用 available-cash 分支；allocation 仍只认常态余额分支，不扩大买入资金或订单权限。 |
| 4.2 | 2026-09-06 | 用户确认有界 KOL 当下判断接口：已发布来源精确回读、Astra xhigh 分析与独立主审、15 分钟当前核验、Book-B 受限买入/退出及独立实盘/模拟消费；统一高点回撤 10%/20% 试点新增风险预算。原始先验 authority=0、永久参数研究门、既有资金/执行/不可变/精确一次边界保持。 |
| 4.4 | 2026-09-07 | 用户确认小草当下明确模式跟随高于普通模式轮动：新增 v2 `xiaocao_mode_overrides`，仅允许 `kol-xiaocao` 已引用且独立复核的来源，在同日不可变 Book-B 候选内恢复 COLD、每模式一只且总席位不变；UNKNOWN/BJSE/非冻结代码/资金及交易安全门不被覆盖。 |
| 1.0 | 2026-06-20 | 首版：架构原则 + book A/B 口径 + 成交模型 + 仓位 + governor + kill-switch + **双钥匙资金边界** + 异常策略 + 不变量。 |
| 1.1 | 2026-06-21 | §2 登记「判断先验（小草蒸馏）」复利记忆层（playbook / REGIME_TIMELINE / distilled / xiaocao_hypotheses.jsonl）+ 新增 MUST NOT：先验不进脊柱、不自动改参，candidate≠verdict。能力层接入 SKILL.md「Xiaocao Judgment Playbook」节，与 FLYWHEEL.md「判断先验→候选假设」两层假设模型对齐。 |
| 1.2 | 2026-06-30 | §2 增加 Benchmark/Watchlist/Research Cohort 中间层：承接老师点名、本地标杆与 raw pool 观察样本，authority=0；明确 cohort 不直接进 paper-buy/确定性脊柱，唯一升级路径仍为 research_run 护栏 + §10 人工门。 |
| 1.3 | 2026-06-30 | 记录 raw-qibao high-open 6%-10% 与 limitlike 子桶的 §10 paper-only 升级边界；仍无实盘授权。 |
| 1.4 | 2026-07-01 | Book T 趋势模拟仓上线：`trend_rules.py` 候选、`paper_record.py --trend-only`、`paper_account_T.json`、`live_monitor.py --book T`、`settle_book_t.py`；snapshot/data_health/context/forward_eval key 升级为 book-scoped；`trend_optimize.py` 接入 `trend_guards` 复利/dd/换手评估并与短线 `continuous_optimize.py` 分离。 |
| 1.5 | 2026-07-02 | 快速探索期 weekly deep review 自动迭代规则：evidence_bundle 硬门槛、固定输入清单、dirty-file 显式确认、proposal/weekly report/change ledger、allowlist staging/current-branch commit；允许 paper/simulation 自动改动，仍禁止账户/缓存/安全/real-capital 授权自动改。 |
| 1.6 | 2026-07-02 | Book T 候选与换股口径细化：新仓按 `aligned/neutral/external` 分层，外部旧方向不买；已持有 `external` 过 T+1 后按 `TREND_POSTURE_MISMATCH` 换出，普通排名变化只等低换手 rebalance，保持趋势袖子仓位但避免银行/保险等防守方向被误当主线。 |
| 1.7 | 2026-07-03 | Book T 错配/低换手 rebalance 改为 morning 成对切换：EOD 不再单边卖出 `external` 或 rebalance-due 行；早盘只有出现可成交替代候选时才 SELL+BUY，同步记录 `paired_morning_switch`，无替代则保持趋势暴露。 |
| 1.8 | 2026-07-05 | AI 情报因子 P2 接入 Book-B 纸面交易：结构化 `agent_review` 短线分参与候选池重排，taxonomy hard-veto 可跳过买入并触发 T+1 后 `AI_EVENT_RISK_EXIT`；关键词舆情仍只作诊断，real-capital 边界不变。 |
| 1.9 | 2026-07-10 | 短线模式辅助指标权限收回为 `shadow_ranking_only`：灰区机制确认 OOS 被拒后，state/regime fitness 不再调制模式收益阈值；保留结构化遥测供排序研究与新样本复验。 |
| 2.0 | 2026-07-10 | 人工确认将共享可执行模式状态机升格为 Book-B 默认纸面成交权限：统一 `executable_net_ret` 证据、D+2 可见性、ACTIVE/PROVISIONAL/COLD/UNKNOWN、★E 门内排序、NAV 批次和 T+1 敞口；历史回放改为调用同一实现。real-capital 边界不变。 |
| 2.1 | 2026-07-10 | 修正模式统计与资金执行错位：信号日按 25%/45%/50% 批次资金权重聚合，ACTIVE 同时要求候选池/四指数 LCB80 为正；近期任一双基准 alpha 均值转负时降为最多 1 只的 PROVISIONAL，模式置信度取双基准保守侧。仍仅 paper/simulation。 |
| 2.2 | 2026-07-11 | Book-B 模拟盘采用六个月、扩展八个月和近期可执行回放共同占优的进攻候选：近期双 alpha 均值与多数日转正直接 ACTIVE；每模式只取第一名；存在 ACTIVE 时批次目标 50%，单票上限 50%。证据聚合权重保持原验证口径，real-capital 双钥匙边界不变。 |
| 2.3 | 2026-07-14 | 收紧运行与账本诚实性：Book-T 阻卖事实优先、四指数完整覆盖、T 状态快照降级、严格配对 A/B 归因、14:25/14:55 拆分、posture 到期、agent-review 有界汇合、run-flow 双层状态，以及 A/B/T 显式 book 身份与可审计历史回填。 |
| 2.4 | 2026-08-15 | Book T 只读已发布且当前的吕晓彤“马车”长期观点，记录主题命中与影子名次；固定 `authority=shadow_only`，不改候选顺序、资格、成交、仓位或退出，升级仍需研究护栏与 §10 人工门。 |
| 2.5 | 2026-08-15 | 阶段一 Book-B broker-neutral seam 固化为无 submit 的人工/只读边界；SELL 绑定 monitor 授权与 owned lot；allocation proof 复用统一整手分配器并以滚动 NAV 验证预算；新增账户级 writer fencing、durable takeover capsule、pending WeCom 重试；broker ownership evidence 明确不替代 canonical paper ledger。 |
| 2.6 | 2026-08-16 | Book T v2 增加 ETF 目录的 cache-first/限流 API seam 与显式 instrument contract；ETF 的 lot、T+0/T+1、买卖费、专有 realtime/minute/daily contract、当前状态和流动性均缺失即 fail-closed，旧股票账本保持兼容。 |
| 2.7 | 2026-08-23 | Book-B live morning 拆为独立 09:20 seam：只消费冻结 ★E 与 broker allocation facts，不等待或回写 09:25 模拟成交；Founder submit/account/receipt 和双钥匙未通过时继续 fail-closed。 |
| 2.8 | 2026-08-24 | 全量核对 Founder 条件、网格、单证券/组合算法及组合交易后，唯一候选写路由固定为 `按证券组合 -> 指定价格`；09:20 预检、09:30 submit floor、账户/回执门禁落地，交易时段 order-id、撤单/一次补单、PassGuard 与双钥匙仍 pending。Book T v2 的 5 日 daily-stability soak 与 20 日 engineering burn-in 拆为独立真实时间门，均保持无 promotion 权限。 |
| 2.9 | 2026-08-24 | 消除首单回执映射的循环门禁：probe 阶段允许 mapping pending，durable claim 后只允许一次初始 canary submit，且必须由同次回执证明账户、order-id、strategy-id 与 mapping；prepare/submit/reconcile 任一 chain uncertainty 都永久禁止自动补单。同 order reconcile 可保留 submit strategy-id，新 order 不得复用旧证据；无 mapping 的 REJECTED 仅在证明从未点击时可终态。无歧义首单经终态/撤单/市场 guard 证明后可最多一次受控 replacement，总 attempt 上限 2 且在 submit boundary 强制。真实交易时段证据和双钥匙状态仍 pending。 |
| 3.0 | 2026-08-24 | 双钥匙 runtime 改为固定 macOS Keychain 项：09:20 先做净化 preflight、每个资金门进程内现读，敏感值不进环境/argv/日志/回执；scoped expiring authorization 仍独立且只可人工交互铸造。Founder 登录回执把 persistent session reuse 与 Keychain 网站密码 fresh-login 设为互斥证据；现有会话不再冒充密码登录，native PassGuard 继续独立 pending。 |
| 3.1 | 2026-08-24 | 按用户授权把资金边界准确重述为同一 macOS principal 下的 Keychain-backed 两条件运行门，不再宣称双主体密码学隔离；严格只接受精确 `true`，拒绝非有限/非正授权与订单金额，登录证据绑定 Founder v7 模板能力并持久化，PassGuard 继续独立 pending/fail-closed。 |
| 3.2 | 2026-08-24 | 修复 Book-B live freeze 与 agent review 的并发漂移：queue producer 在 review 前物化不可变 dated snapshot，live consumer 不再读取会被情报富化的 canonical snapshot；同时把事后 `executable_fillable` 缺省与显式 false 分开，缺省交由 submit 前实时 market guard，显式 false 继续 fail-closed。补齐 proprietary `T` family 与毫秒时钟归一化，并在 live execution boundary 把 BUY 限价向下对齐股票 tick。 |
| 3.3 | 2026-08-25 | Founder v8 增加无 order-id 的前日 UNKNOWN 只读 settlement：仅在精确历史日期、相关委托零、相关成交零、目标持仓零和 submitted/saved/started 全 false 时，以同 plan hash chain 的 absence proof 终结；同日、日期不匹配或不完整证据继续 reconcile-only，禁止重放 submit。 |
| 3.4 | 2026-08-25 | 补齐真实订单跨进程 exact-once：普通 Book-B plan 在任何 prepare/submit 前原子持久化完整 intent；恢复时禁止按新时钟/现金重分配或重开表单，durable CLAIMED 一律视为 chain-uncertain 并只对账。ACK/order-id 后继续同 plan reconcile；只有同 order/strategy 映射、账户绑定和 hash-chain 完整的 CANCELLED/REJECTED 零成交终态可释放首次基数，正成交仍要求 settled NAV。 |
| 3.5 | 2026-08-25 | 按用户明确授权把 Book-B BUY 从旧 09:45 截止扩展为上午/午后连续竞价盘中 continuation；每个新 immutable intent 前刷新并绑定专有 API 的同日实时 market guard，午休、14:57 后、旧 intent 重物化及任何 duplicate submit 继续 fail-closed。严格 hash-chain 的 `pre_entrust_rejected`、账户绑定、attempt=1、零成交且 chain-certain 终态可释放第一批 30,000 元基数。 |
| 3.6 | 2026-08-30 | 将 09:20 实盘路由切为方正证券 `native-app`：OpenCLI 完全退出 native 登录/查询/交易；本地 Vision OCR 读取持仓、委托、成交和资金；以 submit 前零匹配/order-id baseline 与 submit 后唯一新增 exact tuple 对账，UNKNOWN 永不重点击；原生填单清空、账户、资产恒等式及用户真实未报委托已本机验收，撤单/补单仍 fail-closed。 |
| 3.7 | 2026-08-30 | 方正 native 热路径完成真实提交/撤单验收：数量框仅一次 Return，确认窗与成功提示只按唯一原生按钮一次，禁止连续 Return/Y；`6000005` 精确新增后撤为 `已撤`，随后另一次授权撤单把旧 `6000002` 也精确回读为 `已撤`。helper v8 自动收口成功提示；durable submit claim 持久化完整 order-id baseline，UNKNOWN 跨进程仅凭唯一 exact delta 恢复；撤单动作前另落 durable cancel claim，未知后只回读不重放；自动补单继续禁用。 |
| 3.8 | 2026-08-31 | 完成方正 native BUY/SELL 各一次真实提交与对应撤单回归：`6000010`（BUY `512010` 100@0.349）与 `6000012`（SELL `515120` 100@0.710）均零成交回读为 `已撤`。针对实盘暴露的 Vision 低置信误判只增加两类有界冗余证明：撤单方向二字后缀须由精确唯一数值 tuple 与复选框视觉变化共同锚定；当日委托的低置信状态/成交数量须为已知零成交状态并由独立成交表逐 order-id 交叉证明，baseline 与 post-readback mode 分相留证。未知写结果分别保留 helper 点击事实、exact click proof、确认状态与 selection proof，仍禁止重放。 |
| 3.9 | 2026-09-01 | 补齐 Book-B 实盘成交之外的全生命周期：broker-proved ownership 投影为独立 owned lots 与滚动子账户 NAV；日间复用生产 exit policy 生成 lot-bound SELL intent；三张行表+positions 内嵌资金摘要、T+1/流动性/fresh quote、exact-once handoff 全部 fail-closed，独立资金明细页降为诊断；closing 扩权硬绑定 14:55–14:57，EOD settlement 硬绑定 15:00 后；15:10 reconcile 后写不可变 EOD settlement，并作为下一日 live allocation 基准。纸盘账本保持隔离，真实成交仍独占 native TradingExecution 端口。 |
| 4.0 | 2026-09-03 | Book-B native account/allocation/lifecycle 纯读取增加有界完整快照自愈：只对瞬时结构、时效证明、严格资金恒等式或跨表失败重读并持久化尝试证据；不放宽任何 invariant，不重放 broker 写动作，账户/日期不匹配与耗尽状态继续 fail-closed。Automation 皮层负责 test-first 根因修复、durable-state 窄恢复和 5 Why，不改变确定性交易语义。 |
| 4.1 | 2026-09-04 | 修正方正同日 SELL 后资金语义：常态继续要求余额闭合总资产；三表 account snapshot 仅在同一成交表证明正数量 SELL、可用资金与证券市值精确闭合且可取<=余额<=可用时接受未交收卖出款分支，并把实际现金字段写入 hash-bound 回执。live allocation 不消费该例外；两分支都不成立仍 fail-closed。 |
| 4.5 | 2026-09-08 | 修复无副作用 prepare 自愈后的行情过期断点：原 guard 绑定时有效、read-only prepare 已清空且无 claim/order-id/chain uncertainty 时，同一 plan hash 在连续竞价与 recovery deadline 内最多绑定一次不可变 no-cache guard sidecar；只刷新状态/当前价/跌停价/时间，并新增 basket 放弃线复核。terminal/UNKNOWN/已 claim 不可刷新，sidecar 不覆盖、不扩权、不重发。 |
