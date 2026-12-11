# 通用适配器契约（Memory Harness Adapter Contract）

> 性质：**工程实现，非论文结论**。论文只在 ReMe 一个记忆系统上实证；
> 本契约是把方法抽象成可替换接口的工程外推，跨 agent 通用性**未被论文证明**。
> 版本：v1.1.0 ｜ 2026-12-11（契约四能力接口未变；新增 `allow_existing_store` 初始化项用于复用现成存储，防误删）

## 1. 契约目标

任何有状态记忆系统接入本技能，只需实现 4 个能力。脚本主逻辑（`scripts/harness_tune.py`）
**不 import 任何具体实现**，仅通过适配器配置文件（JSON）声明实现路径与参数，
在运行时动态加载。专有系统（如某版本管理后端、某特定模型、某 Agent 框架 CLI）
只能作为默认值/示例出现在 `templates/adapter-example-*.json` 与 `references/`。

## 2. 四个能力接口

| # | 能力 | 接口方法（伪签名） | 语义 | 缺能力时的行为（fail-closed） |
|---|---|---|---|---|
| 1 | **状态快照** | `snapshot(state) -> handle`；`diff(h1, h2) -> {added:[...], removed:[...]}` | 在每个记忆写入单元（session）后留 checkpoint，并能取相邻 diff | `diff` 缺失 → 构建层归因降级为「无法定位源 session/diff」，明示能力缺失，不崩溃（对应验收 C-B5/C-C2） |
| 2 | **轨迹导出** | `trace(query) -> {retrieved:[...], memory_state:..., answer:str, logs:..., tokens:int}` | 拿到某 query 的检索结果、最终记忆、答案与执行轨迹 | 缺 `trace` → 无法归因，判「无法判定」 |
| 3 | **三段可编辑** | `harness_split() -> (code, prompts, config)`；`apply_patch(edit, side) -> new_harness` | 把 harness 拆成 c/p/θ 三面，并对指定面施加编辑 | 缺某面 → 该面候选被门控拒绝（不能编辑即不能声称调优） |
| 4 | **打分** | `score(answer, ground_truth) -> [0,1]` | 可复现评分；LLM judge 须固定 rubric + 种子 | 无 scorer / 无 ground truth → 判「无法判定」，不臆造分数（C-C1） |

## 3. 适配器配置文件（`adapter-*.json`）字段约定

```jsonc
{
  "adapter": "file-snapshot",          // 形态标识（自定，仅标签）
  "implement": {
    "module_path": "scripts/adapters", // 实现模块搜索路径（可缺省）
    "adapter": {
      "module": "ref_file_snapshot",   // 动态加载的模块（四能力由一个类统一提供）
      "class": "FileSnapshotAdapter",
      "init": {"store_dir": "{work_dir}/mem_store"}  // 存储路径必须在 work_dir 内
    }
  },
  "capabilities": ["snapshot", "diff", "trace", "edit", "score"],
  "budget": {"B": 6, "concurrency": 4}, // concurrency>1 → 全量验证并发（每 worker 独立实例）
  "cost": {"alpha_ema": 0.3, "epsilon_uniform": 0.2, "reuse_rho": 0.6}
}
```

- `capabilities` 必须如实声明；脚本按声明走能力探测，缺哪报哪（不猜）。
- 成本参数可被配置文件覆盖；缺省值 = 论文实验值（α=0.3 / ε=0.2 / ρ=0.6 / B=6）。
- **存储安全（v1.1.0）**：`init.store_dir` / `init.db_path` 若在工作目录外且目录非空，
  默认 fail-closed 拒绝（防误删真实记忆目录）；路径用 `{work_dir}/...` 占位落在隔离工作区。
  确需复用现成存储时显式加 `"allow_existing_store": true`，此时不删除任何既有内容。
- **红线**：配置文件里的专有系统名（版本管理后端 / 框架 CLI / 固定模型名）仅作示例；
  主脚本内 grep 不得出现这些字符串。

## 4. 两种形态参考实现（证明通用性，验收 B 组）

| 形态 | 记忆存储 | 快照机制 | 参考实现 |
|---|---|---|---|
| B1 文件+快照型 | 记忆存文件 | 文件复制 / 内容哈希快照（默认示例用 Git commit/diff，**可换**） | `scripts/adapters/ref_file_snapshot.py` |
| B2 内存+DB 版本行型 | 记忆存 SQLite 表 | DB 版本行（无 Git / 无文件快照依赖） | `scripts/adapters/ref_db_snapshot.py` |

两组各自注入同类缺陷（检索漏召回）→ 期望都能归因、生成候选、收敛。
**只有 B1、B2 都通过才判「通用性 dogfood 通过」。**

## 5. 通用化红线（脚本主路径）

- 不得出现专有 Agent 框架模块 import、专有记忆系统模块 import、固定模型名写死；
- 版本管理命令（commit/diff 等）不得硬编码为主路径逻辑（只能作为某快照后端的实现细节，且该实现位于 adapters/ 参考实现内）；
- 上述内容只能以「默认值/示例」出现在 `templates/adapter.*.json` 与 `references/`。
- 自检命令：`python scripts/harness_tune.py --purity-check`（grep 主路径，命中即 FAIL）。
