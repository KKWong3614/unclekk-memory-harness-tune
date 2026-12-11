# UncleKK 记忆 harness 通用调优（unclekk-memory-harness-tune）

给**任意有状态记忆系统**做「体检 + 自动调优」：把低分定位到记忆**构建 / 检索 / 回答**的哪一环，再用门控式候选编辑在少量正式评估内找到**更省 token** 的配置。方法只依赖四能力——状态快照+diff、轨迹导出、harness 拆成 代码/提示/配置(c/p/θ) 三面可编辑、可复现打分；任何 agent 实现即接入。ReMe、Git、AgentScope CLI、特定模型只作为 `references/` 里的参考实现，**不**硬编码进脚本主路径。

**诚实披露**：跨 agent 通用属**工程外推**，论文（HoMe，arXiv:2611.34624，预印本 2026-11-25）只在单一系统上实证，未被论文证明对任意 agent 都有效；LME 分数提升 +0.028 不显著（p=0.25），真正稳健的收益是 query token 下降。详见 [SKILL.md](SKILL.md) 的「边界与风险」段与 `references/`。

## 快速开始 / Quick start

```bash
# 离线自检（纯标准库，零网络、零第三方依赖）
python scripts/harness_tune.py --selftest

# 双后端 dogfood（B1 文件快照型 + B2 DB 版本行型；输出固定到 dogfood-out/）
python scripts/harness_tune.py --dogfood

# 真实调优（直接用成套样例；cases 是位置参数，v1.1.0 修正）
python scripts/harness_tune.py --run templates/example-run/adapter.json \
  templates/example-run/cases.json \
  --candidates templates/example-run/candidates.json \
  --scorer templates/example-run/scorer.json --out ./mht-run

# 通用形式：--run ADAPTER_JSON CASES_JSON [--candidates C.json] [--scorer S.json] [--llm] [--out DIR]
# 注意：cases 不是 --cases；--dogfood 不接受 --out
```

## 目录结构

- `SKILL.md` — 技能主文档（frontmatter 九字段 + 定位/受众/触发/工作流/边界/划界/FAQ/变更记录）
- `scripts/` — 核心脚本 `harness_tune.py`（--selftest / --dogfood / --run / --purity-check）、Agnes LLM 客户端 `llm_agnes.py`、两个参考适配器 `adapters/ref_file_snapshot.py`(B1) 与 `adapters/ref_db_snapshot.py`(B2)
- `templates/` — 适配器契约 `adapter-contract.md` + 两形态示例 `adapter-example-file-git.json`(B1)/`adapter-example-db-snapshot.json`(B2)、用例 schema `cases.schema.json`、打分器 schema `scorer.schema.json`、报告模板 `score-report.md`、`example-run/`（可直接跑的四件套 adapter/cases/scorer/candidates）
- `references/` — `paper-facts.md`（论文可溯源事实，显著性/回退/载体分列）、`engineering-decisions.md`（契约/阈值/三态，标注工程实现）、`reference-implementations.md`（ReMe/Git 仅参考）、`boundary.md`（与既有技能划界）、`dogfood-report.md`（双后端×多种子照实结果）

## English

Automated, evaluation-driven tuning of any stateful memory harness: attribute failures to the build / retrieval / answer layer, then run gated candidate edits within a small formal budget to find a config that is cheaper in tokens. The method depends only on four adapter capabilities (snapshot+diff, trace export, c/p/θ harness editing, reproducible scoring); any agent that implements them plugs in. ReMe, Git, AgentScope CLI and any specific model appear **only** as reference examples under `references/`, never hardcoded into the script's main path.

**Honest disclosure**: cross-agent generality is an **engineering extrapolation**, not proven by the paper (HoMe, arXiv:2611.34624, preprint 2026-11-25, validated on a single system); the LME score gain of +0.028 is not statistically significant (p=0.25) — the robust gain is the query-token reduction. See the "Boundaries & Risks" section of `SKILL.md` and `references/`.

**当前版本**：v1.1.0（2026-12-11）。相对 v1.0.0 修复了答对用例误判、真实 `--run` 崩溃、`--cases` 命令错误三处 bug；新增存储路径护栏（防误删）、并发全量验证、分类别 Δ 实算、输入友好报错、LLM 重试与成套可跑样例（`templates/example-run/`）。详见 `SKILL.md` 变更记录与避坑清单。

**License**: Apache-2.0
