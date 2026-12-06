# 参考实现（reference-implementations）

> 本文件是**专有系统的唯一允许出现处之一**（另一处是 `templates/adapter-*.json` 的示例字段）。
> 主脚本 `scripts/harness_tune.py` 及 `scripts/adapters/` 内**不得**硬编码下列系统名。
> 这些是论文的验证载体，**不是方法本身**；跨 agent 通用未被论文证明。

## 1. ReMe（agentscope-ai/ReMe，3854⭐，Apache-2.0）

论文验证载体：file-native 记忆系统 + 插件式 harness。

| 能力 | ReMe 侧实现 | 本技能对应抽象 |
|---|---|---|
| 状态快照 | 每个 session 后把记忆文件 commit 到版本管理后端 | `FileSnapshotBackend`（`scripts/adapters/ref_file_snapshot.py`，B1；快照可用内容哈希替代版本管理后端） |
| 轨迹导出 | 评测 trajectory（retrieved / memory / answer / logs / tokens） | `FileTrace` |
| 三段可编辑 | plugin 拆 c/p/θ，runtime 固定 | `HarnessSplitEdit` |
| 打分 | 官方协议 + LLM judge | `DeterministicScorer`（离线默认）/ llm-judge（走 Agnes） |

## 2. 版本管理后端（commit/diff）

论文用 Git 做 session 级 checkpoint + diff（trajectory-guided attribution 的基础）。
本技能把它抽象为「快照存储」：

- **B1 参考实现**（`ref_file_snapshot.py`）：默认 `backend=content-hash`（文件复制 + 哈希指纹，零外部依赖）；`git_backend` 仅作为**可配置默认值示例**出现在适配器 JSON，**不在主路径执行任何版本管理命令**。
- **B2 参考实现**（`ref_db_snapshot.py`）：SQLite 表 + `version` 列 + `memory_change_log` 变更日志表；`snapshot` = 自增版本行，`diff` = 按版本区间查变更日志。**无任何文件快照 / 版本管理后端依赖**。

## 3. AgentScope CLI / 特定模型（qwen）

论文在 AgentScope 生态 + 上海交大等机构、qwen 系列模型上验证。本技能：
- 主路径**零** AgentScope CLI 调用、**零**固定模型名；
- LLM 环节一律走 **Agnes 平台**（`agnes-3.0-flash`，OpenAI 兼容端点，`scripts/llm_agnes.py`），这是**用户指定**的合规约束，非论文设定；
- 任何把方法「绑定」到 AgentScope/qwen 的写法都属违规（验收 C-B4 用 grep 主路径核验）。

## 4. 本技能自带参考适配器（可运行、纯标准库）

| 文件 | 形态 | 用途 |
|---|---|---|
| `scripts/adapters/ref_file_snapshot.py` | B1 文件+快照型 | 验收 C-B2；文件复制/哈希快照，无任何专有依赖 |
| `scripts/adapters/ref_db_snapshot.py` | B2 内存+DB 版本行型 | 验收 C-B3；sqlite3（标准库），无文件快照依赖 |
| `scripts/llm_agnes.py` | LLM 通道（可选） | 仅 `--llm` 时加载；OpenAI 兼容端点，凭据走环境变量，密钥不落盘 |

> 红线自检：`python scripts/harness_tune.py --purity-check` 对 `scripts/` 主路径与 adapters 参考实现做字符串扫描（`agentscope` / `import reme` / 固定模型名 / 版本管理命令硬编码），命中即 FAIL（验收 C-B4）。
