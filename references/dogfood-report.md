# dogfood 报告（HoMe 通用版 · unclekk-memory-harness-tune）

## v1.1.0 复验注记（2026-12-11，KK 本机 Windows / Python 3.13.14）

针对 SkillHub 评测报告（4.6/5）改进后本机复跑，全部通过：

- `--selftest` **26/26 PASS**（v1.0 为 21/21；新增：答对不误判、存储护栏拒绝/授权复用、并发与串行结果一致、分类统计实算）。
- `--dogfood` B1+B2 × 3 seeds（42/7/2026）全「调优成功」，逐项一致：Δscore=0.34、Δtok=−32.9%、归因检索层=5/9 构建层=1/9、门控拒绝=1、正式评估=3/6；C1/C2/C3 全 fail-closed；纯净性 CLEAN；`universal=true`。
- `--purity-check` CLEAN；真实 `--run templates/example-run/*` 闭环通（n=5<min_n=30 → 正确判「证据不足」，分类别 Δ 实算产出，报告含并发口径）。
- 与 v1.0 数值一致的结论：归因收敛、双后端一致性、fail-closed 三态均未被改进破坏。差异：构建/复用计数 9/25→9/16（并发全量验证改用独立 adapter 实例，计数口径分离，属预期）。
- 本注记只记录本机实跑事实；下方为 v1.0.0 由 hermes 代执行的原始报告，保留不改。

> 执行方式：codex 会话 shell 无法启动（logon 1920），全部实跑委托 hermes 代执行
> （任务链：第三单 t-…125844 → 第四单 t-…130837 → 第五单 t-…131323，2026-12-05），
> 运行环境 Python 3.12（hermes 实跑用 python3.12，PYTHONHOME/PYTHONPATH 置空）。
> 合成记忆系统 ≠ 真实 agent 效果复现——本报告只证「机制可跑通、双后端一致、多种子一致」，
> **不证**「任意 agent 都有效」（跨 agent 通用未被论文证明）。

## 迭代缺陷史（诚实披露：门禁抓到的真实 bug，均已修复并复跑，未删用例掩盖）

| 轮次 | 缺陷 | 根因 | 修复 |
|---|---|---|---|
| 第三单 | selftest 20/21：「归因-构建层+源session → None」 | `ref_base.py build_key()` 缓存键只用 session_id 列表、忽略 writes/deletes 内容 → 同结构不同内容的用例互串构建缓存 | 缓存键纳入会话内容（`[session_id, writes, deletes]`） |
| 第三单 | dogfood B2 崩溃 `TypeError: Strings must be encoded before hashing` | `ref_db_snapshot.py` 指纹 `sha256(json_dumps(...))` 传 str 未 encode | `sha256(blob.encode('utf-8'))` |
| 第四单 | 上轮修复引入 B2 回归：`AttributeError: 'DbBackend' object has no attribute '_items_at'` | 重写时 L62 误写 `self._items_at(...)`（应为公开 `items_at`） | 整文件重写修正 + 核对全部 SQL 占位符与绑定值数量一致 |
| 第五单 | 全绿 | — | B1+B2 × 3 seeds 全「调优成功」，universal=PASS |

## A 组 · 单后端闭环（B1 文件+快照型，seed 42）

| 项 | 期望 | 实测（第五单） | 判定 |
|---|---|---|---|
| 归因：检索层≥4、构建层≥1（k6 源 session 追到 s6_2） | 检索层≥4、构建层≥1 | 检索层=5/9、构建层=1/9（k6 构建层，源 session 经 diff 追到） | PASS |
| 门控：c-prompt 探索期被拒，不耗正式预算 | gate_reject≥1 | 门控拒绝=1，正式评估=3/6（<B） | PASS |
| 最优候选在 6 次正式评估内 | formal_used≤6 | 正式评估=3/6 | PASS |
| 全量验证：Δscore>0 且 Δtoken≤0% → 调优成功 | 调优成功 | best=c-relevance，Δscore=0.34，Δtoken=−32.9%，n=9，p=0.0078125（第三单同值），CI=[0.236,0.444] | PASS |
| 构建等价复用（ρ=1.0 确定性） | reuses≥1 | 构建=9 次 / 复用=25 次 | PASS |
| selftest（含三分支/门控/EMA/复用/bootstrap/符号检验/4 类 fail-closed/纯净性） | 全过 | 21/21 PASS，EXIT=0 | PASS |

## B 组 · 跨后端通用性（关键，单后端不构成通用）

| 后端 | 形态 | seeds 42/7/2026 | 归因一致 | 收敛一致 | 判定 |
|---|---|---|---|---|---|
| B1 文件+快照型 | 文件复制 + 内容哈希快照（git_backend 仅示例，不执行） | 调优成功 ×3 | 检索层=5/9、构建层=1/9 ×3 | best=c-relevance，Δscore=0.34，Δtok=−32.9% ×3 | PASS |
| B2 内存+DB 版本行型 | SQLite 版本行 + 变更日志（无文件快照/版本管理后端） | 调优成功 ×3 | 与 B1 完全相同 ×3 | 与 B1 完全相同 ×3 | PASS |

**通用性总判（C-B6）**：B1、B2 双后端 × 3 seeds 全部「调优成功」，归因/收敛逐项一致，
纯净性 CLEAN → **universal=true（双后端通过，通用性判定 PASS）**。

## C 组 · fail-closed（第五单实测）

| 用例 | 期望 | 实测 | 判定 |
|---|---|---|---|
| C1 无 ground truth（9 例 GT 置 null） | 无法判定，不臆造分数 | 「无法判定」 | PASS |
| C2 adapter 缺 diff 能力（k6 触发构建层） | 明示「能力缺失: diff」，不崩溃 | capability_gaps=[diff]，k6 note=「能力缺失: diff（构建层无法定位源 session，不崩溃、不猜测）」，无异常 | PASS |
| C3 样本 n=4 < min_n=30 | 证据不足，不硬算显著性 | 「证据不足（n=4 < min_n=30）」 | PASS |
| C-C3 llm-judge 缺 rubric | 无法判定（scorer 装载即拒） | selftest「fail-closed-llm缺rubric」PASS | PASS |

## 纯净性（C-B4，第五单）

- `--purity-check` 扫描 `scripts/`（主路径 harness_tune.py + llm_agnes.py + adapters/*.py）：
  专有框架 / 记忆系统 / 固定模型 / 版本管理命令字符串 → **CLEAN，EXIT=0**。
- 专有内容仅存在于 `templates/adapter-example-file-git.json`（git_backend 示例字段）
  与 `references/reference-implementations.md`（ReMe/Git 参考说明），符合红线。

## 多种子一致性（C-D5）

- 3 个种子（42/7/2026）重跑 B1/B2：verdict、best、Δscore、Δtoken、归因分布、门控计数**逐项相同**
  （确定性打分器 + 种子可复现采样）→ 归因与收敛结论不因种子翻转。

## 环境与依赖（C-D1/C-D2/C-D3）

- Python 3.12（hermes 实跑 python3.12，PYTHONHOME/PYTHONPATH 置空）；
  `import numpy` / `import scipy` 均 ModuleNotFoundError → 统计全纯标准库（bootstrap 2000 次重采样 + 精确二项符号检验），零 scipy、零 numpy，干净解释器可跑 selftest。
- 自适应采样：EMA α=0.3、均匀探索 ε=0.2（可配置覆盖）；记忆复用：构建等价按 ρ 复用（dogfood 用 ρ=1.0 确定性，构建 9/复用 25）。

## LLM 路径（C-D4，条件项）

- 本次离线 dogfood **未调用 LLM**（判 N/A）；`llm_agnes.py` 仅 `--llm` 时加载，
  凭据只读用户级环境变量 AGNES_BASE_URL/AGNES_API_KEY，密钥打码不落盘，无凭据 fail-closed「无法判定」。

## 诚实项

- 合成缺陷（recency 漏召回 + 构建层删除）是构造样本；真实业务记忆场景未复现。
- 两次门禁回归（缓存键互串、B2 编码/方法名）证明 fail-closed 门禁有效——**判错已如实记录并修复复跑，未删用例**。
- 任务书 1.1 表「token 下降 p<10⁻⁴」未在 arXiv 全文逐项列示（全文附录 A.1 仅定性"显著"），本技能不采信该具体阈值（见 paper-facts.md §C-1）。

## 结论（第五单，2026-12-05 13:15）

- A 组：PASS（selftest 21/21 + B1 闭环全过）
- B 组双后端：**universal=true**（B1+B2 × 3 seeds 全过，归因/收敛一致）
- C 组：PASS（C1/C2/C3/C-C3 全 fail-closed）
- 纯净性：CLEAN
- 未解决项：`unclekk-skill-spec` 磁盘缺失（14 条规范未逐项审计，仅 quick_validate 结构校验通过）；
  论文级事实「LME +0.028 不显著（p=0.25）」属如实披露，非技能缺陷；
  Windows 原生 python 3.12 stdlib SRE mismatch（环境事实，hermes 以 uv venv 3.13 + pyyaml 6.0.4 跑 quick_validate 绕过，结果真实）。
