# 把同日未决下的独立持仓观察与卖单放行分开评审

- mode: PROPOSAL_ONLY
- source: output/research/app_b_forward/app_lifecycle.json
- requires_confirmation: False

## 为什么需要你看
12月17日另一代码未决时，独立持仓九档缺评。现行同日门明确，缺当时可卖量与报价。

## 建议动作
仅提议原监测负责人评估可审计的只读观察，保留订单门。先核原同账户同日、完整持仓、T+1和时钟。观察不产生下单、额度或重试授权。

## 证据包
```json
{
  "problem_observed": "16日仅T+1，17日可卖仓整日缺评，18日跨日恢复。",
  "attribution": "原APP与稀疏入口均受同日未决门约束。",
  "evidence_artifact": "output/research/weekly_audit_20261218/watch.json",
  "baseline_vs_variant": "原门不动，评估观察是否可隔离及其耗时，不事后补卖。",
  "overfit_check": "按不同代码、同码、账户错误、持仓缺证、无可卖量分别验证。",
  "change_scope": "只读可行性审查，不改变程序或授权。",
  "rollback": "撤回提议，保持原门与历史凭证。"
}
```
