# 工程决策（engineering-decisions）

> 本文件只收录**工程实现、非论文结论**的裁决与阈值。论文事实见 `paper-facts.md`。
> 每条裁决标注依据（任务书分叉点 / 论文事实 / 用户指定）。

## 1. 技能形态（任务书 2.1 分叉 1）
- **裁决**：本技能是**离线评估驱动的调优编排器 + 适配器契约**；不是记忆系统本身、不是运行时安全护栏。
- **依据**：论文是 harness 层自动优化；运行期护栏归 SHE（`unclekk-safety-harness-evolution`），存储归 `cross-agent-memory`。

## 2. 通用化边界（任务书 2.1 分叉 2，用户指定）
- **裁决**：强抽象——方法只依赖「可快照+diff / 可打轨迹 / 三段可编辑 / 可复现打分」四能力；任何 agent 实现即接入。
- **红线**：脚本主路径零专有模块 import、零版本管理命令硬编码、零固定模型名；专有系统只进 `templates/` 与 `references/` 作示例。
- **披露**：跨 agent 通用**未被论文证明**（论文只验证 ReMe + AgentScope CLI + qwen），dogfood 只证「机制可跑通」。

## 3. 诊断方法（任务书 2.1 分叉 3）
- **裁决**：三分支归因（回答/检索/构建）+ 会话级 diff 定位；版本管理后端换成「快照存储接口」。
- **缺能力降级**（fail-closed，对应验收 C-B5/C-C2）：
  - 缺 `diff`：构建层归因只到「记忆里没有」，明示「无法定位源 session/diff（能力缺失: diff）」，**不崩溃、不猜**。
  - 缺 `trace`：整 case 判「无法判定」。
  - 缺 `score` 或 ground_truth 为 null：判「无法判定」，不臆造分数（C-C1）。

## 4. 判定哲学（任务书 2.1 分叉 4）
- **三态输出契约**：`调优成功 / 无法判定 / 证据不足`，无第四态，禁止「基本通过」。
- **样本阈值**：`n < min_n`（缺省 min_n=30）→ 判「证据不足」，**不硬算显著性**（C-C2）。
- **打分可复现性**：LLM judge 必须 rubric + seed 双固定，缺一判「无法判定」并告警（C-C3）；离线默认 deterministic。
- **显著性算法**（纯标准库）：
  - 分数差用 **bootstrap 95% CI**（B=2000 重采样，种子可复现；CI 跨 0 → 不显著）；
  - 配对方向用 **符号检验**（正态近似 p，n≥8；n<8 直接报「样本过小，不判显著性」→ 证据不足）；
  - 不依赖 numpy/scipy（本机 2026-12-05 实测两者皆不可用，Python 3.12.10）。
- **双维度**：分数与 token 同报；token 差报绝对值 + 百分比 + 显著性（同法）。
- **类别回退单列**：逐 category 比 baseline，回退项进报告「类别回退」栏（对照论文：LME multi-session、BEAM KU/IE/summarization token）。

## 5. 门控具体规则（论文 A6/A7 的落地启发式）
- **阶段**：`formal_used < B/2` 为探索期；探索期候选须满足「信息流改动」=True（改动 memory schema / 构建 / 检索信息流），否则 **prompt-only / config-only 表面编辑被拒**；被拒候选**不消耗正式预算**（冒烟测试口径）。
- **信息流判定启发式【工程实现】**：候选编辑的 diff 分类器——触及 `code` 面或 `config` 中 schema/index/top_k/阈值等键 → 信息流改动=True；仅改 `prompts` 文本或 `config` 中纯措辞键 → False。
- **后半**（formal_used ≥ B/2）：解禁微调，prompt/config-only 候选可进冒烟。
- 预算 B 缺省 6（论文值），可被适配器配置覆盖；concurrency 缺省 28。

## 6. 成本压缩三件套（论文 A8 数值）
- **EMA 自适应采样**：每候选维护 per-case 难度权重 `w`，`w ← (1−α)w + α·loss`，α=0.3；下一轮选 top-k 难例 + 以 ε=0.2 概率均匀补随机例（防覆盖塌缩）。**各候选评估子集不同 → 聚合分不可直接横比**（论文提醒，报告强制标注）。
- **记忆复用**：候选构建侧与已构建记忆**等价**（构建参数哈希相同）→ 以 ρ=0.6 概率复用（不重建），只重跑检索/回答/打分（验收 C-D3）。
- **并发**：concurrency=28（论文值；离线 dogfood 单进程串行即可，参数保留在配置）。

## 7. LLM 合规（C-D4，条件项）
- 仅 `--llm` 且 scorer.method=llm-judge 时启用；**一律走 Agnes**（`agnes-3.0-flash`，OpenAI 兼容端点 `scripts/llm_agnes.py`）。
- 凭据：`AGNES_BASE_URL` / `AGNES_API_KEY` **只从用户级环境变量读**；对 `apihub.agnes-ai.com` 走 NO_PROXY 直连；**密钥不落盘、日志打码**。
- 无凭据 → LLM 判分路径 fail-closed「无法判定」；离线 dogfood 全程 LLM=N/A。

## 8. 规范门禁 fail-closed 替代（任务书 0.3/0.4）
- `unclekk-skill-spec` **磁盘缺失**（2026-12-05 核验 `~/.workbuddy/skills/` 无此目录；hermes 实机复核确认 7 个划界技能存在、spec 缺失）。
- `spec_audit.py --strict` 不可用 → 改用 `skill-creator/scripts/quick_validate.py`（**位置参数** `quick_validate.py <skill_dir>`，已实机探明非 `--skill`）做结构校验。
- **报告必须写**：「unclekk-skill-spec 磁盘缺失，未执行 14 条规范逐项审计，仅做结构校验」；**禁止**写「规范审计通过」。

## 9. 预算与成本护栏（任务书第 5 节）
- 默认 B=6、EMA/复用开；LLM 走 Agnes 时按 case 数 × 候选数估算调用量，超预算上限（可配）即停并如实记录。
- 不宣称 scaling law；不宣称堆环境/堆候选必更优（论文 B10）。

## 10. 落库与回报
- 技能落库 `C:\Users\Administrator\.workbuddy\skills\unclekk-memory-harness-tune\`（slug 查重 2026-12-05：与 cross-agent-memory / anti-memory-blackhole / openhuman-memory-fix / unclekk-harness / unclekk-safety-harness-evolution 均不重名）。
- 回报 KK：技能路径、适配器契约、dogfood 三组成果与双后端通用性证据、审计结果、未解决问题（含 spec 缺失、numpy 缺失偏差）。
