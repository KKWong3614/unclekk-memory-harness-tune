# 论文事实卡（paper-facts）

> 一手来源：HoMe arXiv:2611.34624v1 全文（HTML，约 92,592 字符，2026-12-05 经 hermes 联网核对，全文与 abs 页均可达 200）。
> 本地材料：`D:\图书馆\raw\paper-home.md`（15 行摘要级）、`D:\图书馆\wiki\papers\paper-home.md`（59 行编译层）、`D:\图书馆\KK\论文翻译\home.md`（41 行中文译稿）。
> 交叉核对结论：**19 项一致 / 0 项冲突 / 1 项无法核对**（下文 §C）。
> 本文只列**论文可溯源事实**；凡「工程实现」一律标【工程实现，非论文结论】。

## 0. 载体与诚实披露（强制载入）

- 论文：`HoMe: Toward Practical Harness Optimization of Memory Systems for AI Assistants`，**arXiv:2611.34624v1，2026-11-25 预印本**（非同行评议发表）。
- 作者含 Hong Mei、Linpeng Huang（AgentScope 生态 + 上海交大等）；机构与 AgentScope 生态相关。
- 代码仓 `agentscope-ai/ReMe`，**3854⭐**（GitHub API 核验于 2026-11-27），Apache-2.0。
- **统计结论必须照写**：LME-S 分数 +0.028 **未达统计显著（p=0.25）**；BEAM +0.054 显著（p=0.0002）；真正稳健的收益是 query token 下降（LME −59.3% / BEAM −40.7%）。禁止笼统宣称「分数显著提升」。
- **类别回退必须照写**：LME multi-session 0.836→0.806（token 54.5K→19.3K）；BEAM knowledge update −0.108（0.779→0.671）；information extraction −0.074（0.809→0.735）；BEAM summarization 分数 0.693→0.726 但 **token 161.7K→173.2K 反升**。优化是「以约 5–6% 平均分换 token」，**不是无损**。
- **跨 agent 通用未被论文证明**：论文只在 ReMe（file-native）+ AgentScope CLI + qwen 模型上验证；本技能的适配器契约属【工程实现，非论文结论】。

## A. 机制事实（全文 §2 / 方法节）

| # | 事实 | 出处 |
|---|---|---|
| A1 | harness 定义为三元组 `h=(c,p,θ)`：可执行代码 c、提示 p、配置 θ（memory schema、index 选项、阈值等）；**语言模型固定、不在 h 内** | 全文 §2 Preliminaries |
| A2 | 系统按 session 演化 `m_t=C_h(m_{t-1},s_t)`；检索 `r_q=R_h(m_T,q)`；回答 `a_q=A_h(q,r_q)` | 全文 §2 |
| A3 | 构建阶段每个 session 后将记忆文件 commit 到版本管理后端，相邻 diff 精确记录该 session 的改动（trajectory-guided attribution） | 全文 |
| A4 | 失败三分支归因：r(q) 含信息→回答层；仅 m(T) 含→检索层；均无→构建层（再追源 session 与 diff） | 全文（对应任务书决策树） |
| A5 | 并行 case 诊断（map-reduce）：多 Case Study Agent 独立诊断→Diagnoser 交叉印证→按失败机制分组→链接负责 harness 代码 | 全文 |
| A6 | 门控：观察到无约束 optimizer 早期偏改 prompt/配置；预算前半 `B/2` 优先结构探索（改记忆表示/构建/检索信息流），拒绝 prompt-only / 参数-only / 不改信息流的表面编辑；后半解禁微调 | 全文 candidate gating |
| A7 | 冒烟测试拒绝的候选**不消耗正式评估预算** | 全文 |
| A8 | 成本压缩：自适应采样 EMA `α=0.3`（Eq.4）、均匀探索 `ε=0.2`（Eq.5）；构建等价候选以 `ρ=0.6` 复用已构建记忆（reuse 概率）；实验预算 `B=6`、concurrency 28（经原文 LaTeX 核验） | 全文实验设置 |

## B. 实验数字（全文 Table 1 / 正文 / Appendix A）

| # | 事实 | 出处 |
|---|---|---|
| B1 | Table 1 LME：A-MEM 0.740/19.8K；SimpleMem 0.728/37.7K；ReMe 0.888/43.9K；MemPro 0.812/96.9K；HoMe 0.916/17.9K（3.0 calls） | 全文 Table 1 |
| B2 | Table 1 BEAM：ReMe 0.650/101.8K；MemPro 0.693/65.4K；HoMe 0.704/60.4K（6.7 calls） | 全文 Table 1 |
| B3 | 相对 MemPro：LME +10.4pp、token −81.5%；BEAM +1.1pp、token −7.6% | 全文正文 |
| B4 | 显著性：BEAM score +0.054，95%CI[0.028,0.082]，p=0.0002；LME +0.028，95%CI[−0.016,0.072]，**p=0.25 不显著**；两基准 token 下降均显著 | 全文 Appendix A.1 |
| B5 | 类别回退：LME multi-session 0.836→0.806（54.5K→19.3K）；BEAM KU −0.108（0.779→0.671）；IE −0.074（0.809→0.735）；summarization 分数 0.693→0.726 但 token 161.7K→173.2K 反升 | 全文（类别分析） |
| B6 | 跨基准迁移双向有效：BEAM→LME 0.908@26.6K vs MemPro 0.800@42.2K；LME→BEAM 0.639@39.0K vs MemPro 0.617@113.1K | 全文 Table 2 / A.4 |
| B7 | BEAM 两次独立搜索 0.704 / 0.720，均在经验 Pareto 前沿 | 全文 Table 2 / A.4 |
| B8 | 优化耗时 BEAM 10.4h vs MemPro 11h23m；HoMe 总 token 185.2M vs MemPro 331.2M（−44.1%） | 全文 efficiency |
| B9 | 编辑覆盖 code/prompt/config；LME 1,379 行编辑、BEAM 1,242 行编辑；MemPro 只改 prompt/参数 | 全文 case studies |
| B10 | 搜索规模：535 环境 / 3000+ 运行 / 60000+ 交互；论文明确**无 scaling law**（不能证明环境数/提案数与收益的单调关系） | 全文 |

## C. 无法核对项（fail-closed 单列）

| 项 | 任务书原注 | 核对结果 | 处理 |
|---|---|---|---|
| C-1 | 「两基准 token 下降均 p<10⁻⁴」（任务书 1.1 表） | arXiv 全文 Appendix A.1 仅对 token 下降作**定性**「显著」表述，**未逐项列示 token 差值的 p 值（<10⁻⁴ 无原文位置可溯）** | 不采信该具体阈值；报告只写「两基准 query token 下降均统计显著（全文附录 A.1 定性表述）」 |

## D. 工程实现清单（非论文结论，逐条标注）

- 【工程实现】通用适配器契约（四能力：快照+diff / 轨迹导出 / 三段可编辑 / 可复现打分）——论文只在 ReMe 验证，抽象成可替换接口是本技能外推。
- 【工程实现】快照存储抽象：版本管理后端（commit/diff）只是参考实现之一；可用文件复制/内容哈希、DB 版本行替代。
- 【工程实现】评测用例与 scorer 的通用输入 schema（`templates/cases.schema.json`、`templates/scorer.schema.json`）；ground truth 缺失时的 fail-closed「无法判定」规则。
- 【工程实现】三态输出契约（调优成功 / 无法判定 / 证据不足）、token/成本统计口径、门控的 diff 分类规则（prompt-only / 参数-only 判定启发式）。
- 【工程实现】纯标准库统计（bootstrap CI / 符号检验）——论文环境依赖 numpy/scipy 与否不明，本技能按「本机 scipy 不可用、numpy 亦不可用」实测降为纯标准库。
- 【工程实现】跨 agent 迁移测试用例（任务书第 6 节 B 组：文件快照型 + DB 版本行型双后端）。
