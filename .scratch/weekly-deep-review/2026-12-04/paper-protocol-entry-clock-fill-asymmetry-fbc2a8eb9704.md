# 在原入选09:46研究中，延后臂相对早臂的主要净差来自两时点可成交集合不同，而非双方均成交等量的入场价格。

负责人 xiaocao-weekly-deep-review / existing entry-clock research owner。下次复核 2026-12-11。

12-01原09:31 outside_limits留下现金，09:46 000530新增3300/2900股，12-02扣费亏3243.32/2995.20；11-30共同等量正常价差仅+611.06。现三机会不足普遍结论，原观测作为提出机制的探索数据，不计入新独立样本。

12-11复核协议/数据链与新自然覆盖；首20新成熟机会作机制诊断，原selected首40固定决策保持。

适用shortline-book-b-v1逐笔guard与既有entry-clock-forward-v1资金约束。冻结2026-12-07起全部原selected日期、同代码原09:31/09:46资格/价格/量、原限价与成交、T+1/退出。新增只读资金对照为原09:46与仅把早臂未成交、晚臂可成交部分保留现金，另列共同股等量价格分解；各100000元、不把留现金调给他单，原单数量/容量上界不增。按两档原注册成本并单列3bp最低5元、过户0.1bp、卖税5bp、5/15bp冲击敏感性；给出资金净值、回撤、额外收益/避损、删最佳和独立后续日期。风险限制为两成本最大回撤不高于原晚臂、无APP allocation/原账户写。由另一审阅者从冻结事件逐分重算、核所有零/缺证/未平仓及前后段；不足保留缺口，不修改原registered trial。

本周冻结的依据与交接条件

```json
{
  "insight_id": "entry-clock-fill-asymmetry",
  "date": "2026-12-04",
  "input_manifest_sha256": "3fea3fe60bb5f6f89f7ac7fcab8a2edd91eaf41f7cc996ac69248fe700d81cac",
  "evidence": [
    {
      "path": "output/research/entry_clock_forward/reviews/2026-12-04.json",
      "sha256": "be1336250073e6efd221de15cc273cc7f45df2d9b3294de19144d7348fdf2eb5",
      "locator": "/studies/selected"
    },
    {
      "path": "@weekly/mode_cash_review",
      "sha256": "3fea3fe60bb5f6f89f7ac7fcab8a2edd91eaf41f7cc996ac69248fe700d81cac",
      "locator": "$"
    },
    {
      "path": "output/research/entry_clock_forward/evidence/83f4ce6e3263526fc623de300f30da388abfc1d7b5597ad5c566447126df4f69.json",
      "sha256": "83f4ce6e3263526fc623de300f30da388abfc1d7b5597ad5c566447126df4f69",
      "locator": "/days/2026-12-01"
    }
  ],
  "eligibility": null,
  "handoff": null
}
```
