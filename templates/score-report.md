# 调优结果报告模板（score-report）

> 用法：`scripts/harness_tune.py` 按本模板生成报告。**三态结论**必须落在「判定」栏：
> 「调优成功 / 无法判定 / 证据不足」。禁止「基本通过」类模糊表述。

```
# 记忆 harness 调优报告 — {suite} @ {adapter}
日期：{date} ｜ 执行：codex ｜ 种子：{seed}

## 1. 输入
- 适配器形态：{form}（B1 文件快照 / B2 DB 版本行 / 自定义）
- 用例数 n={n}（min_n={min_n}）；scorer={method}{(rubric+seed)}
- 预算 B={B}；成本参数 α={alpha} ε={epsilon} ρ={rho}
- 缺陷注入：{defect_desc}（dogfood）/ —（真实接入）

## 2. 归因（三分支 + 会话 diff）
| case | 失败层 | 证据（retrieved 含信息? memory 含?） | 源 session / diff |
|---|---|---|---|
| {case_id} | 回答层 / 检索层 / 构建层 | … | {session_id}: {added/removed} |
构建层且缺 diff 能力 → 明示「无法定位源 session（能力缺失: diff）」，不崩溃。

## 3. 候选编辑与门控
| 候选 | 面(code/prompt/config) | 信息流改动 | 阶段 | 门控结果 |
|---|---|---|---|---|
| C{ i } | … | … | 探索(used<B/2)/微调(used≥B/2) | 通过 / 拒绝(prompt-only,不耗预算) |

## 4. 双维度结果（分数 vs token）
| 指标 | 基线 | 最优候选 | Δ |
|---|---|---|---|
| 平均分 | {base} | {best} | {delta} |
| 平均 query token | {base_tok} | {best_tok} | {delta_pct}% |
| 总评估 token | … | … | … |

### 显著性（fail-closed）
- 分数差 {delta}，bootstrap 95% CI [{lo},{hi}]，符号检验 p={p}
  - n < min_n → **证据不足**，不报显著性（C-C2）
  - CI 跨 0 → 不显著
- token 差：{说明}
- 类别回退单列：{category}: {base_cat}→{cand_cat}（{回退幅度}）

## 5. 采样口径声明（强制）
自适应采样（EMA α / 均匀 ε）使各候选在不同子集上评估，**聚合分不可直接横比**；
最终选择依据综合判断（分数 + token + 类别回退），非单一聚合分。

## 6. 判定
- [ ] 归因分支正确
- [ ] 候选在 B 次正式评估内改善且 token 未异常增长（dogfood 通过线）
- [ ] 显著性/回退如实（无「分数全面提升」表述）
- 三态结论：**调优成功 / 无法判定 / 证据不足**
- LLM 路径：{N/A（离线）/ Agnes 已用（model={m}，密钥未落盘）}

## 7. 诚实披露
- 合成记忆系统 ≠ 真实 agent 效果复现；机制跑通 ≠ 任意 agent 有效（跨 agent 通用未被论文证明）。
- 未解决项：{…}
```
