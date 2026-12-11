# 2026-12-11 周度执行复核

本周原账户有完整买卖，也有不可补的观察缺口。正确执行止损不等于选股有效；旧订单未决也不等于今天没有可用资金。当前需继续保护四川长虹原 3,600 股，并保留实际费用、现金和研究缺窗。

本次 Automation `xiaocao-weekly-deep-review`、Thread `01a26514-87e0-7593-a983-ebec4a5e6293`，唯一 gate 于 20:29:42 取得小时锁。原 PTY 24954 / run `20261211T122942-bfb05f03d1f8` 于 20:41:02 结束，process=0、deterministic=succeeded、supporting=degraded。支持降级包括未完成 agent review 与历史 posture，不能据此反写确定性失败。未再运行 weekly、交易生产者、历史 checkpoint 或 APP 操作。

原计划 [original-plan.json](../../output/research/weekly_audit_20261211/original-plan.json) SHA256 `c5c59b5fef7151406061c56e1a4e73dbcc0b4e5fffc70f5ec061c59f4479eed6`，manifest `7a735564c2e7b04c4fea465a6e7ca262a61bfc5d35d841ee441b45d7f0c4cf4b`。1,790 条 manifest 文件和扩展原件映射合计 3,031 个路径/哈希核对通过。watch 中 9 份 closing/EOD 终态与 wait/orders 侧件分开。33 份 daily、32 个稳定义务逐项回应，旧缺原件不因较新摘要消失。

## 实际订单和财务

以下为 APP 服务端仿真原同单成交，与 Paper 和研究模型分账。逐项来源及定位在[订单工作底稿](../../output/research/weekly_audit_20261211/weekly-order-effects.json)。

| 日期 | 原 lot / 方向 | 柜台号 | 成交数量及价格 |
| --- | --- | --- | --- |
| 12-07 | 002076 独立用户探索 BUY | 6001150 | 100 @ 2.19 |
| 12-07 | 002165 HARD_STOP SELL | 6001193 | 2,000 @ 6.14 |
| 12-07 | 300659 HARD_STOP SELL | 6001205 | 1,300 @ 11.15 |
| 12-08 | 600467 原基线 BUY | 6000031 | 1,600 @ 2.99 |
| 12-08 | 002076 SELL | 6005659 | 100 @ 2.21 |
| 12-10 | 600467 SELL | 6005967 | 1,600 @ 3.45 |
| 12-11 | 600839 原基线 BUY | 6000060 | 3,600 @ 8.04 |

12-11 原单 09:27:46 委托，原服务成交时间为 09:37:21；09:46:54 才取得同 6000060 的 full readback。晨间 `unresolved`/当时未证成交保留，不用后读覆盖。09:46 子单在此之前因 ordinary_leg_unreconciled 不提交，后来的父成交不能复活它。

本周暂计 marked NAV 59,833.44→59,160.79，−672.65、−1.1242%；资金 head 未变，净投入 65,845.40。周末现金 30,792.79、自有市值 28,368.00。61 单实际费、现金 reserve 和五个本周应结算日仍待核，最终净利润与正式结算未知。四指数同日期等权价格变动约 −0.0884%，不能代替同暴露、同资金与实费配对。见[资金底稿](../../output/research/weekly_audit_20261211/weekly-economics.json)。

12-04 红宝丽 2,000 股 7.13→12-07 6.14，毛亏 1,980；中孚 1,300 股 12.06→11.15，毛亏 1,183。两笔较上周 mark 的新增变动为 −1,140/+312，合计 −828。上周五 T+1、本周首个有证可卖保护窗口执行退出均成立，但不能证明损失不可改善。首次改变风险份额的是原两模式各 25% 的入场分配；其买前 mode return 均正，原非正 mode-cash 假说不能解释这批亏损。市场暴露、选择、隔夜缺口和止损时钟仍是竞争解释，缺可执行配对不下因果定论。

## 原失败、当前影响及原因

读取了冻结的 12-07 与 12-11 `raw-failures.json`、原 terminal/log、精确订单事件及每日归档，并非仅采信 daily 的结论。原任务工具失败逐项区分诊断错误、独审拒绝、正确的无重复写门、账户读取失败和真实存储失败。

**容量重复失效。** 12-07 09:55/10:25 与 12-11 10:25，原 stdout 明确在 `book_b_forward.transact → atomic_write(state.json) → stream.write` 抛 errno 28；12-07/11 T consumer 又在 frozen temporary 写入失败。已存在的 hash-valid state 与未提交的新 checkpoint 分开。12-10 ACK 临时写失败另有原 token 恢复证明，不是业务重放。

因果链为：临时文件写入失败 [observed] → 文件系统无空间 [observed errno28] → 前次清缓存的余量随后再次耗尽 [observed 多日期] → 容量管理未保障下一高写窗口 [inference] → 增长来源、峰值预算和预警责任为何没有提前闭环仍 unknown。权限故障不能解释 errno28；磁盘低余量也不能未经平台证据就解释所有调度漏窗。测试和昨天复盘没有提供持续容量接受证明，故不能宣布治理已修好。

本次原 weekly 构建时仅余约 261 MiB。只移除 Library/Caches 中 mtime/atime/ctime 均超过 14 天、名字符合 Chromium 数据对象的 HTTP 缓存，复核元数据未变后删除 536,875,393 字节并 fsync；未触及 profile、cookies、session、index、updater、模型或业务证据。可用空间回升约 926 MiB，原 runner 成功只证明当前写入恢复。[精确范围与回执](../../output/research/weekly_audit_20261211/cache-space-restoration.json)。原 runtime/storage owner 在下一高写前仍须核实际峰值与增长，不能靠再次删除不可变研究来收口。

**12-11 10:25 保护观察缺口。** 原 run 于 10:27:00 开始，120 秒截止 10:29:00，终态 `NATIVE_AX_ACCOUNT_SURFACE_NOT_READY:incomplete`。故障发生在 ensure_native_ready 的账户绑定前置，尚未取得本槽完整保护评估。原 owner 后续恢复只读 surface，但没有原 receipt-bound 同槽 continuation，不能重启旧槽。原失败 probe 完整 payload 未由终态证明；不能仅据 incomplete 状态放宽账户绑定或猜测修复。直接触发、缺少安全 continuation、预检为何没有捕获与更深机制分别保留，后两者仍待原恢复证据。下一合法新槽可独立核门，不宣称旧槽已恢复。

12-11 九个保护槽中七个完整评估均 T+1/sellable0；09:35 原订单仍 pending 与上述 10:25 是两处缺口。下午另有 LIMIT_DOWN_NO_BID。没有可卖量不能授权 SELL；七个成功槽不能抹去两个缺口，也不能用两个缺口虚构当时本可卖出。600839 当日毛 mark −576，选择/时点质量仍需研究。

**12-07 五个无业务槽。** 10:55、13:25、13:55、14:25、closing 只有 pending 后约 0.8–1.5 秒 auto archive，未证明 actual Thread/first command。原 RRULE/ACTIVE 以及缺 WARN 只界定证据，不能证明当时运行；本周其余自然窗口成功反证持续停用，但不补五个样本。平台归档根因未知，未无依据修改正常调度或接管其他 owner。

## 历史范围与新窗口

三个历史 UNKNOWN：000572 SELL 6007019、301382 SELL 6004811、688028 BUY 无精确柜台号，原 claim 与同代码门保留。原普通 DAY 的首次 CLAIMED 起源、后续日期和完整当前持仓证明其未来现金占用及相关未归属敞口为 0；这不是历史零成交、原订单终态或每天新增释放现金。旧 BUY 的 28,040.81 是历史最大承诺上界。

本周 fresh `submit_origin_bound` v2 与 600467/600839 的独立准入成交反证“旧 UNKNOWN 必然全账户停买”。下一交易日仍需新日期、同账户完整持仓、当前 cash/owned/risk 与真实资金门。当前 owned 600839=3,600，不能被 DAY 到期擦除。

KOL 的五项判断接口已部署，但 12-10/11 原独审为 changes_required，未发布新 policy；原基线 ACTIVE 交易和 Paper 自身 kill0 分别成立。准备计数、JSON 可读、当前投影和正式采用不是同一证明。原来源/判断 owner 在原预算内处理具体事实与条件 scope，weekly 未重做来源发布。

Book T 控制账、原 immutable snapshot 和 v2 consumer 分开。12-07/11 producer0/consumer1 是存储失败，不是已修竞态复发；received_snapshot_only 和 0 正式账变更不能充当完整语义、consumer checkpoint 或 5/20 连续工程验收。

## 只读校验修复与验收

原冻结 DAY close 保留 12-04 拆单影子的 `exit_gaps.normal/stress=[2026-12-07]` 和 net difference=null，虽随后股份已模型退出，也不能追认缺失窗口。周读取器复算时遗漏 exit_gaps，错误期待 +82.13/+84.13 而标 split_difference_mismatch。生产生成器原本正确保留 null；故修复对象是读取器，不是旧研究记录。

为保持原计划不变，本周用原读取版本封存报告/ledger；随后仅补读取器相同的退出缺口条件及原 gap 透传，针对有缺口/null、缺口却报数值、无缺口正确值和错误值验证。最终源码/测试、独立 Standards/Spec 结果与部署读回记录在本次[收尾证据](../../output/research/weekly_audit_20261211/closeout.json)。不运行第二个 weekly、不重算旧 DAY、不改变账户或扩大试验权限。下一自然 weekly 才证明新读取采用。

预计下一交易日 12-14，必须由原 calendar 确认。原 APP owner 保持唯一 runner 和原 2,100 秒准备预算；09:20 前核当前现金/自有 lot/风险/新 dated v2、容量及部署，09:24 复验会话。600839 重新核次日可卖和盘口后按原保护规则处理。下一 EOD 须实际读取本周 32 回复，delivery 与 human ACK 仍分开；下一 weekly 为 **2026-12-18**。
