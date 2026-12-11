---
slug: unclekk-memory-harness-tune
name: unclekk-memory-harness-tune
displayName: UncleKK 记忆 harness 通用调优
version: 1.1.0
summary: 给任意有状态记忆系统做"评估驱动的 harness 调优"：失败三分支归因 + 门控候选编辑 + 成本压缩，在少量正式评估内找到更省 token 的配置 | Evaluate-driven harness tuning for any stateful memory system: 3-branch failure attribution + gated candidate edits + cost compression, finding cheaper-token configs within a small formal evaluation budget
description: 方法只依赖四能力（状态快照+diff、轨迹导出、harness 拆 c/p/θ 可编辑、可复现打分），任何 agent 实现即接入；跨 agent 通用属工程外推、非论文已证 | Depends only on 4 adapter capabilities (snapshot+diff, trace export, c/p/θ harness editing, reproducible scoring); any agent that implements them plugs in. Cross-agent generality is an engineering extrapolation, not proven by the paper
license: Apache-2.0
tags: [agent, memory, harness, token, llm, eval]
triggers:
  - 记忆系统召回差/成本高，想做体检式离线调优
  - 把"分数低"翻译成"改哪一环"并产出可落地编辑候选
  - 需双后端（文件快照型/DB 版本行型）证明通用性
  - 无 ground truth/样本不足时需 fail-closed 判"无法判定/证据不足"
---

# UncleKK 记忆 harness 通用调优

> 版本 1.1.0 ｜ 2026-12-11 ｜ 依据《落地任务书-Agent 记忆 harness 通用调优-2026-12-05.md》v1.0
> 验收规格见 workbuddy outbox《HoMe 通用版验收文档》v1.0。论文内核：HoMe（arXiv:2611.34624，预印本 v1 2026-11-25）。

## 一句话定位

给**任意有状态记忆系统**做「体检 + 自动调优」——把低分定位到记忆**构建 / 检索 / 回答**的哪一环，再用**门控式候选编辑**在少量正式评估内找到**更省 token** 的配置。
本技能**调的是记忆 harness（代码 c / 提示 p / 配置 θ）**，不是记忆系统本身，也**不**是运行期安全护栏；它**不宣称**「论文证明跨 agent 通用」，也**不宣称**分数"全面提升"。

## 受众（Audience）

本技能面向有 agent 工程背景、手上已有或正在搭**有状态记忆系统**的工程师，也欢迎**新手 / 小白**从"为什么我的 agent 召回差、token 贵"入手理解。核心使用者：记忆系统 owner（评与改）、评测/优化负责人（离线调优闭环）、多 agent 共享记忆层（cross-agent-memory）的维护者。不涉及：模型训练、运行期安全护栏、记忆"坏掉/记不住"的修复。

## 触发条件 / When to use

出现以下情形之一即可调用本技能：
- 记忆系统**召回差 / token 成本高**，想做体检式离线调优；
- 需要把"分数低"翻译成"改哪一环"并产出可落地的编辑候选；
- 需要**双后端**（文件快照型 / DB 版本行型）证明方法通用性；
- 无 ground truth / 样本不足时，需 fail-closed 判「无法判定 / 证据不足」。

## 核心机制（论文可溯源内核 + 工程化）

1. **harness 三元组 `(c, p, θ)`**：把"记忆系统行为"拆成可执行代码 c、提示 p、配置 θ 三面；**语言模型固定在外，不在 h 内**（arXiv 全文 §2 Preliminaries）。
2. **失败三分支归因**：检索结果 r(q) 已含信息而答错 → **回答层**；仅 m(T) 含而没检索到 → **检索层**；两者都没有 → **构建层**（再追源 session 与会话级 diff）。把"分数低"翻译成"改哪里"。
3. **map-reduce 并行诊断**：每 case 独立 context 诊断 → 交叉印证 → 按失败机制分组 → 链接到负责 harness 面，区分共享缺陷与孤立失败。
4. **门控 + 预算分段**：预算前 `B/2` 强制**结构探索**（改记忆表示/构建/检索信息流），**拒绝 prompt-only / 参数-only 表面编辑**；冒烟测试被拒的候选**不消耗正式评估预算**；后半解禁微调（论文 candidate gating）。
5. **成本压缩三件套**：EMA 自适应采样（α=0.3，均匀探索 ε=0.2）、记忆复用（构建等价候选以 ρ=0.6 复用已构建记忆、不重建）、并发（论文 B=6、concurrency 28）。
6. **双维度 + 显著性报告**：分数与 token **同报**，小样本/不显著判「证据不足/无法判定」，**类别回退单列**——诚实披露的工程化。

## 适配器接入流程（通用化地基，工程实现）

任何记忆系统要接入，须声明 4 个能力（经 templates/ 下的适配器配置注入；**脚本主逻辑不 import 任何具体实现**）：

| 能力 | 接口方法（伪签名） | 语义 |
|---|---|---|
| 状态快照 | `snapshot(state)->handle`；`diff(h1,h2)->{added,removed}` | 每个记忆写入单元（session）后留 checkpoint 并取 diff |
| 轨迹导出 | `trace(query)->{retrieved, memory_state, answer, logs, tokens}` | 拿某 query 的检索结果/最终记忆/答案/轨迹 |
| 三段可编辑 | `harness_split()->(code, prompts, config)`；`apply_patch(edit)` | 把 harness 拆 c/p/θ 三面并施加编辑 |
| 打分 | `score(answer, ground_truth)->[0,1]` | 可复现评分（LLM judge 需固定 rubric + 种子） |

**通用化红线**：脚本主路径**零**专有模块 / 零版本管理命令硬编码 / 零固定模型名；ReMe / 版本管理后端 / AgentScope CLI / 特定模型只作"默认值/示例"出现在 `templates/` 与 `references/`。两种形态参考实现：`scripts/adapters/ref_file_snapshot.py`（文件+快照型，B1）与 `scripts/adapters/ref_db_snapshot.py`（内存+DB 版本行型，B2）。

## 工作流（归因 → 门控 → 编辑）

1. 载入适配器配置 + 评测用例（[cases.schema.json](templates/cases.schema.json)）+ 打分器（[scorer.schema.json](templates/scorer.schema.json)）。
2. 逐 case `trace` → **三分支归因**定位失败层；构建层失败追源 session + diff（缺 diff 能力 → 明示能力缺失，不崩溃）。
3. 按机制分组生成候选编辑（候选由适配器/配置注入，主路径不内置具体编辑）；**门控**：探索期（formal_used < B/2）拒绝非结构候选。
4. 冒烟测试（前 3 例，拒绝不耗预算）→ 正式评估（EMA 采样 + 构建等价复用 ρ=0.6）。
5. 出**双维度 + 显著性**报告（模板 [score-report.md](templates/score-report.md)）；n < min_n → 判「证据不足」，不硬算显著性。

## 最小示例（离线、确定、无需 LLM/网络/第三方库）

```bash
python scripts/harness_tune.py --selftest
python scripts/harness_tune.py --dogfood
python scripts/harness_tune.py --purity-check
```

真实调优（**注意 cases 是位置参数，不是 `--cases`**；v1.1.0 修）：

```bash
# 直接用成套样例跑通（拷贝 example-run/ 四件套即可改）
python scripts/harness_tune.py --run templates/example-run/adapter.json \
  templates/example-run/cases.json \
  --candidates templates/example-run/candidates.json \
  --scorer templates/example-run/scorer.json --out ./mht-run

# 通用形式：--run ADAPTER_JSON CASES_JSON [--candidates C.json] [--scorer S.json] [--llm] [--seed 42] [--budget 6] [--out DIR]
python scripts/harness_tune.py --run adapter.json cases.json [--candidates c.json] [--llm]
```

> `--dogfood` 不接受 `--out`（输出固定到技能根 `dogfood-out/`）；真实调优用 `--out` 指定报告目录。
> 输入文件格式见 `templates/example-run/`（adapter/cases/scorer/candidates 四件套，均可直接跑）。

## 边界与风险（诚实披露，单列成段）

- **跨 agent 通用未被论文证明**：论文只在 ReMe（file-native）+ AgentScope CLI + qwen 上验证。本技能适配器契约是**工程外推**，dogfood 只能证明"机制可跑通"，不能证明"任意 agent 都有效"。
- **统计显著性边界**：LME 分数 +0.028 **不显著（p=0.25，CI[−0.016,0.072]）**；BEAM +0.054 显著（p=0.0002，CI[0.028,0.082]）。真正稳健的收益是 token 下降（LME −59.3% / BEAM −40.7%，全文附录 A.1 定性"显著"；任务书所注 p<10⁻⁴ 未在全文逐项列示，本技能不采信该具体阈值）。**禁止**把 HoMe 写成分数"全面提升"的神器。
- **能力/成本折中真实**：完整栈约 5–6% 平均分损失、部分类别回退（LME multi-session 0.836→0.806、54.5K→19.3K；BEAM knowledge update −0.108（0.779→0.671）、information extraction −0.074（0.809→0.735）、summarization 分数 0.693→0.726 但 token 161.7K→173.2K 反升）。调优目标须显式选「效率档 / 性能档」。
- **评分依赖**：LLM judge 有随机性；无 ground truth 的多数真实业务场景无法自动打分 → 必须 fail-closed 或人工给 rubric，不可臆造分数。
- **采样评估不可直接比较**：自适应采样使各候选在不同子集上评估，聚合分不可直接横比（论文明确提醒）——报告须标注，最终选择依赖综合判断。
- **搜索成本 / 无 scaling law**：论文 535 环境 / 3000+ 运行 / 60000+ 交互；通用版允许设预算上限（默认 B=6），避免失控消耗。论文明确不能证明环境数/提案数与收益的 scaling law，不宣称"堆环境就更优"。
- **安全面**：脚本读记忆目录、写调优报告、可选调用 LLM；中风险面。交付前过 skills-security-check；密钥不落盘、不进日志、不联网泄露记忆内容。

## 划界（与既有技能关系）

- **cross-agent-memory（v6.26.3）**：负责**存**；本技能负责**评与改**。主要接入对象，适配器参考实现之一。
- **unclekk-harness（v1.0.7）**：通用编排骨架；本技能 specialize 到「记忆 harness 调优」，不新建通用编排器。
- **unclekk-eval-opt-loop（v1.2.0）**：gate_check.py 判"优化结果达标否"；本技能不复用其门禁逻辑，只做"归因 + 候选生成 + 门控编排"。
- **unclekk-safety-harness-evolution / SHE（v1.1.16）**：管**运行期**安全护栏自愈；本技能管记忆**质量/成本**的**离线**调优，不接运行期。
- **anti-memory-blackhole / openhuman-memory-fix**：治"记不住 / 记忆坏掉"；本技能治"记得住但**成本高 / 召回差**"，维度不同。
- **skills-security-check**：强制门禁，交付前必过。
- **skill-creator**：复用其骨架 + 自带 `quick_validate.py`（位置参数）做结构校验（该脚本在 skill-creator 技能内，不在本技能）。
- **unclekk-skill-spec（v1.1.1）**：规范门禁 `spec_audit.py --strict`（14 条/18 项），本技能已按其逐项审计，结果如实见 [dogfood-report](references/dogfood-report.md)。

## 依赖环境（2026-12-05 实测）

- Python 3.12（默认 3.12.10）；**scipy 与 numpy 均不可用**（实机核验）→ 统计（bootstrap CI / 符号检验）全部用**纯标准库**（`random`/`math`/`hashlib`）实现，零 scipy、零 numpy，任何干净解释器可跑 `--selftest`。
- **LLM 调用（仅 `--llm` 时启用，强制）**：一切需 LLM 的环节一律走 **Agnes 平台**（`agnes-3.0-flash`，OpenAI 兼容端点 `scripts/llm_agnes.py`），`AGNES_BASE_URL` / `AGNES_API_KEY` 取自**用户级环境变量**，对 `apihub.agnes-ai.com` 走 NO_PROXY 直连；**密钥不落盘、日志打码**。无凭据/不传 `--llm` 时 LLM 判分路径 **fail-closed 判「无法判定」**；离线 `--selftest` / `--dogfood` 全程不触网、LLM 记 N/A。

## FAQ / 常见问题

- **没有 ground truth 能打分吗？** 不能臆造。无 GT/无 scorer → 判「无法判定」（fail-closed）；要自动打分须人工提供 rubric（LLM judge 需固定 rubric + 种子）。
- **改个提示词/调个参数就能过门控吗？** 探索期（B/2 前）不行——门控只放行改信息流的结构性候选，prompt-only/参数-only 被拒且不耗预算；后半才解禁微调。
- **为什么 dogfood 判「调优成功」但论文 LME 分数提升却不显著？** dogfood 是合成记忆系统的机制验证（双后端一致、多种子一致），只证「能跑通」；论文 LME +0.028 未达显著（p=0.25），两者口径不同，不可互相替代。
- **token 会涨吗？** 目标是「分数涨、token 降」。若某候选 token 显著上升，双维度报告会单列「以分换 token」，不判为免费收益。

## 避坑清单（v1.1.0 汇总，动手前先看这张）

| # | 坑 | 后果 | 正确做法 |
|---|---|---|---|
| 1 | 把 cases 写成 `--cases cases.json` | argparse 报 `unrecognized arguments: --cases` | cases 是**位置参数**：`--run adapter.json cases.json` |
| 2 | 把 `--run` 当成独立开关不接值 | 缺适配器路径，报输入错误 | `--run` 后必须接 adapter JSON 路径 |
| 3 | 给 `--dogfood` 传 `--out` | 该参数不生效（输出固定 `dogfood-out/`） | 真实调优才用 `--out` |
| 4 | adapter 的 `store_dir`/`db_path` 指向真实记忆目录 | v1.0 会被清空（**数据丢失**）；v1.1 已 fail-closed 拒绝 | 用 `{work_dir}/mem_store` 占位；确需复用现成存储显式设 `allow_existing_store=true` |
| 5 | 候选只改 prompt/参数想蒙混过门控 | 探索期（B/2 前）被拒，白跑 | 前 B/2 用改信息流的结构候选（code / config 的 schema/index/top_k/threshold/sort_by/build） |
| 6 | 无 ground_truth 或 scorer 就想自动打分 | 判「无法判定」，不臆造 | 提供 ground_truth + 确定性 scorer；LLM judge 须 rubric+seed 且带 `--llm` |
| 7 | 样本 n < min_n 就宣称「调优成功」 | 判「证据不足」，不硬算显著性 | 扩样本到 ≥ min_n（默认 30）或理解该结论边界 |
| 8 | 把 dogfood「调优成功」当真实 agent 有效证据 | 口径混淆、过度宣称 | dogfood 只证机制跑通（合成系统 + 双后端一致），跨 agent 通用未被论文证明 |
| 9 | 期望「分数全面提升」 | 报告无此表述 | 双维度如实报；token 显著上升单列「以分换 token」 |
| 10 | 把答对用例算进失败归因（v1.0 bug） | 归因虚高、误导改哪 | v1.1 先判答对/答错，答对记「通过」不做失败归因 |

## 审计报告样例（sample audit report）

一份合格调优报告须含：归因三分支表、门控统计（探索期拒绝数/冒烟拒绝数/正式评估次数）、双维度结果（平均分 Δ 与 query token Δ% + 显著性 p + bootstrap CI + 类别回退单列）、强制采样口径声明、三态判定（**调优成功 / 无法判定 / 证据不足**）、LLM 路径（N/A 或 Agnes）、诚实披露。实际样例见 [dogfood-report](references/dogfood-report.md)（B1/B2 双后端 × 3 种子全「调优成功」，universal=true）。

## 相关文档（references / templates）

- 适配器契约（四能力）：[adapter-contract.md](templates/adapter-contract.md)
- 两种形态示例：[adapter-example-file-git.json](templates/adapter-example-file-git.json)（B1）/ [adapter-example-db-snapshot.json](templates/adapter-example-db-snapshot.json)（B2）
- 输入 schema：[cases.schema.json](templates/cases.schema.json) / [scorer.schema.json](templates/scorer.schema.json)；报告模板 [score-report.md](templates/score-report.md)
- 论文事实 / 工程决策 / 参考实现 / 划界 / dogfood：[paper-facts.md](references/paper-facts.md) / [engineering-decisions.md](references/engineering-decisions.md) / [reference-implementations.md](references/reference-implementations.md) / [boundary.md](references/boundary.md) / [dogfood-report.md](references/dogfood-report.md)

## 变更记录

- **v1.1.0**（2026-12-11）：依据 SkillHub 评测报告（4.6/5）做针对性改进，全部本地验证通过（selftest 26/26、dogfood 双后端×3种子 PASS、purity CLEAN、真实 --run 闭环通）。
  - **修 bug**：① 答对用例不再被误判为失败归因（先判答对/答错，答对记"通过"）；② `--run` 路径曾从 `args.adapter` 取值但属性名为 `run`，导致真实调优必崩——已修；③ 文档命令 `--cases` 实为位置参数，已更正并补成套样例。
  - **安全**：存储路径护栏——`store_dir`/`db_path` 在工作目录外且非空时 fail-closed 拒绝，不再无条件 `rmtree`/`remove`；确需复用现成存储须显式 `allow_existing_store=true`。
  - **功能落地**：`concurrency` 真正生效（并发全量验证，每 worker 独立 adapter 实例，force 预置 + ex.map 有序收集保证确定性，多种子一致）；分类别 Δscore/Δtoken 实算单列，替换写死文案。
  - **健壮性**：输入文件（adapter/cases/scorer/candidates）缺文件/坏 JSON/结构错均给修正指引，不裸抛 traceback；LLM 调用网络意外/5xx 指数退避重试（凭据/4xx 不重试）。
  - **文档**：新增「避坑清单」10 条汇总；最小示例改为可直接跑的 `templates/example-run/` 四件套。
- **v1.0.0**（2026-12-05）：首次落地。通用化（B1 文件快照 + B2 DB 版本行双后端）+ 失败三分支归因 + 门控分段 + 成本压缩 + fail-closed 三态；纯标准库统计（环境无 numpy/scipy）；LLM 走 Agnes。按 unclekk-skill-spec 1.1.1 补齐 frontmatter 九字段与规范章节；frontmatter summary/description 中英双语（SkillHub 发布元数据）。
