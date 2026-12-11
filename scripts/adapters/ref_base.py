"""参考适配器共享基座（纯标准库，零专有依赖）。

设计（见 references/reference-implementations.md）：
- SynthMemory：确定性合成记忆管线（build / retrieve / answer / tokens），语言模型固定在外；
- BaseAdapter：四能力契约骨架（快照 / diff / 轨迹 / 三段编辑 / 打分）+ 构建缓存复用（ρ）。

B1（文件+快照型）与 B2（内存+DB 版本行型）仅存储后端与 diff 实现不同，
行为完全一致 —— 这正是「形态不同、契约相同」的通用性证明（验收 B 组）。
主路径（harness_tune.py）只面向契约，不感知具体后端。
"""
import hashlib
import json
import os
import re
import shutil


def _tokens(text):
    return re.findall(r"[a-z0-9]+", str(text).lower())


def _f1(a, b):
    """内容词 F1（确定性打分器基础）。"""
    ta, tb = set(_tokens(a)), set(_tokens(b))
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    prec, rec = inter / len(ta), inter / len(tb)
    return 2.0 * prec * rec / (prec + rec)


def gt_present(texts, ground_truth, threshold=0.5):
    """判定「GT 信息是否存在于给定文本集合」（确定性，供三分支归因用）。"""
    if not ground_truth:
        return False
    return any(_f1(t, ground_truth) >= threshold for t in texts)


class SynthMemory:
    """确定性合成记忆系统。

    基线 harness 默认含注入缺陷 sort_by=recency（只取**最新写入的** top-k 条，
    忽略相关性）→ 早期写入的相关条目被挤出 top-k（检索漏召回缺陷样本）；
    修复候选改 sort_by=relevance（同 top_k 下分数改善且 token 不增，验收 A 组通过线）。
    回答器可配置：code=empty（回答层缺陷面：答案置空）/ truncate-first / echo。
    """

    def __init__(self, backend, harness):
        self.backend = backend
        self.harness = harness

    def build(self, sessions):
        items, handles = [], []
        for s in sessions:
            for d in s.get("deletes", []):
                items = [x for x in items if x != d]
            items.extend(s.get("writes", []))
            handles.append(self.backend.snapshot(items, session_id=s.get("session_id", "?")))
        return items, handles

    def retrieve(self, query, items):
        cfg = self.harness.get("config", {})
        top_k = int(cfg.get("top_k", 3))
        sort_by = cfg.get("sort_by", "relevance")
        scored = [(self._overlap(query, it), idx, it) for idx, it in enumerate(items)]
        if sort_by == "relevance":
            scored.sort(key=lambda t: (-t[0], t[1]))
            picked = scored[:top_k]
        else:  # recency（注入缺陷面）：只取最新写入的 top-k 条
            scored.sort(key=lambda t: t[1])
            picked = scored[::-1][:top_k]
        return [t[2] for t in picked]

    @staticmethod
    def _overlap(query, item):
        q, i = set(_tokens(query)), set(_tokens(item))
        return len(q & i)

    def answer(self, query, retrieved):
        code = self.harness.get("code", "echo")
        prompts = self.harness.get("prompts", {})
        joined = " | ".join(retrieved)
        if code == "empty":  # 回答层缺陷面：答案置空（模拟弱回答器）
            return ""
        if code == "truncate-first":
            return " ".join(_tokens(joined)[:6])
        return ("%s %s" % (prompts.get("template", "").strip(), joined)).strip()

    @staticmethod
    def query_tokens(retrieved):
        return 20 + sum(len(it) // 4 for it in retrieved)


class BaseAdapter:
    """四能力契约骨架。子类只需实现 _make_backend / _make_scorer。

    构建缓存（验收 C-D3）：build_key = f(code, config.schema, sessions 全量内容)
    —— 检索参数（sort_by/top_k）与提示词不影响构建；构建等价候选按 ρ 复用
    已构建记忆，不重建。ρ=1.0 时确定性全复用（selftest/dogfood 用，保证多种子一致）。
    注意：缓存键必须含会话内容（writes/deletes），否则同 session_id 列表但内容
    不同的用例会互串缓存（构建层归因追错源 session）。
    """

    FORM = "base"
    BUILD_SENSITIVE_KEYS = ("schema",)

    def __init__(self, init_cfg=None, work_dir=None):
        self.init_cfg = dict(init_cfg or {})
        self.work_dir = work_dir or os.getcwd()
        self.backend = self._make_backend()
        self.scorer = self._make_scorer()
        # harness 三元组 (c, p, θ)：语言模型固定在外
        self.harness = {
            "code": "echo",
            "prompts": {"template": "Answer using retrieved memory:"},
            "config": {"top_k": 3, "sort_by": "recency", "schema": "flat-items"},
        }
        self.counters = {"builds": 0, "reuses": 0}
        self.reuse_rho = 1.0
        self._build_cache = {}
        self._case_artifacts = {}

    # ---- 后端/打分器由子类提供（形态差异点）----
    def _make_backend(self):
        raise NotImplementedError

    def _make_scorer(self):
        return DeterministicScorer()

    # ---- 能力 1：状态快照 / diff（经后端；缺能力由主路径 fail-closed 处理）----
    def has_diff(self):
        return hasattr(self.backend, "diff")

    def snapshot(self, state, session_id):
        return self.backend.snapshot(state, session_id)

    def diff(self, h1, h2):
        return self.backend.diff(h1, h2)

    def items_at(self, handle):
        """取某快照内的条目集合（供构建层 diff 追源）。"""
        return self.backend.items_at(handle)

    # ---- 能力 2：轨迹导出（构建走缓存复用）----
    def build_key(self, sessions):
        h = self.harness_split()
        payload = {"code": h["code"],
                   "cfg": {k: v for k, v in h["config"].items()
                            if k in self.BUILD_SENSITIVE_KEYS},
                   # 缓存键必须含会话内容（writes/deletes）：同 session_id 列表
                   # 但内容不同的用例不得互串缓存（否则构建层归因追错源 session）。
                   "sessions": [[s.get("session_id"),
                                  s.get("writes") or [],
                                  s.get("deletes") or []] for s in sessions]}
        return hashlib.sha1(
            json.dumps(payload, sort_keys=True, ensure_ascii=False)
            .encode("utf-8")).hexdigest()

    def build_memory(self, sessions, force_build=False):
        """构建记忆（每 session 留快照）。构建等价 + 非强制 → 复用不重建。"""
        key = self.build_key(sessions)
        if key in self._build_cache and not force_build:
            self.counters["reuses"] += 1
            return self._build_cache[key]
        built = SynthMemory(self.backend, self.harness).build(sessions)
        self._build_cache[key] = built
        self.counters["builds"] += 1
        return built

    def run_case(self, case, items):
        """对已构建记忆跑一个 case：检索→回答→token（不打分，打分走能力 4）。"""
        mem = SynthMemory(self.backend, self.harness)
        q = case["query"]
        retrieved = mem.retrieve(q, items)
        ans = mem.answer(q, retrieved)
        return {
            "retrieved": retrieved,
            "memory_state": items,
            "answer": ans,
            "logs": {"top_k": self.harness["config"].get("top_k"),
                     "sort_by": self.harness["config"].get("sort_by"),
                     "code": self.harness.get("code")},
            "tokens": SynthMemory.query_tokens(retrieved),
        }

    def trace(self, case, force_build=False):
        """完整轨迹（含每 session 快照，供构建层追源 session/diff）。"""
        q = case["query"]
        items, handles = self.build_memory(case.get("sessions", []), force_build)
        out = self.run_case(case, items)
        out["handles"] = handles
        self._case_artifacts[case.get("case_id", q)] = {"items": items, "handles": handles}
        return out

    def artifacts(self, case_id):
        return self._case_artifacts.get(case_id, {"items": [], "handles": []})

    def gt_present(self, texts, ground_truth):
        """归因谓词：GT 信息是否已出现在给定文本集合（确定性 F1≥0.5）。"""
        return gt_present(texts, ground_truth)

    # ---- 能力 3：三段可编辑（harness 拆 c/p/θ + apply_patch）----
    def harness_split(self):
        return {"code": self.harness["code"],
                "prompts": dict(self.harness.get("prompts", {})),
                "config": dict(self.harness.get("config", {}))}

    def apply_patch(self, edit, side):
        h = self.harness_split()
        if side == "code":
            h["code"] = edit if isinstance(edit, str) else (edit or {}).get("code", h["code"])
        elif side in ("prompts", "config"):
            if isinstance(edit, dict):
                h[side].update(edit)
        else:
            raise ValueError("unknown side: %r" % side)
        self.harness = h
        return h


class DeterministicScorer:
    """确定性打分器：内容词 F1，pass 阈值 0.5。无 LLM、可复现（rubric/seed 固定）。"""

    def __init__(self, pass_threshold=0.5, seed=42, rubric="deterministic-f1"):
        self.pass_threshold = pass_threshold
        self.seed = seed
        self.rubric = rubric

    def __call__(self, answer, ground_truth):
        if ground_truth is None:
            return None  # 主路径 fail-closed → 无法判定
        return round(_f1(answer, ground_truth), 4)

    def passes(self, s):
        return s is not None and s >= self.pass_threshold


class UnsafeStoreError(ValueError):
    """存储路径位于工作目录之外且非空，未经显式授权 → 拒绝，防误删真实记忆目录（v1.1.0）。"""
    pass


def _is_within(path, parent):
    p, q = os.path.abspath(path), os.path.abspath(parent)
    try:
        return p == q or os.path.commonpath([p, q]) == q
    except (ValueError, OSError):
        return False


def prepare_store(path, work_dir, allow_existing=False, kind="dir"):
    """准备存储路径，fail-closed 防误删真实记忆目录（v1.1.0 新增）。

    安全规则：
      - 路径在 work_dir 内（本技能隔离工作区）→ 允许重建（清理后新建）。
      - 路径在 work_dir 外：不存在/空 → 允许创建（无删除动作）；
        非空且 allow_existing=True → 复用，绝不删除内容；
        非空且未授权 → UnsafeStoreError（给修正指引）。
    kind="dir"→目录；kind="file"→单文件（如 sqlite）。
    """
    target = os.path.abspath(path)
    work = os.path.abspath(work_dir or os.getcwd())
    inside = _is_within(target, work)
    if kind == "dir":
        exists = os.path.isdir(target)
        nonempty = exists and bool(os.listdir(target))
    else:
        exists = os.path.isfile(target)
        nonempty = exists and os.path.getsize(target) > 0

    if inside:
        if kind == "dir":
            if os.path.isdir(target):
                shutil.rmtree(target, ignore_errors=True)
            os.makedirs(target, exist_ok=True)
        else:
            if os.path.exists(target):
                os.remove(target)
            parent = os.path.dirname(target)
            if parent:
                os.makedirs(parent, exist_ok=True)
        return target

    if nonempty:
        if allow_existing:
            if kind == "dir":
                os.makedirs(target, exist_ok=True)
            return target  # 显式授权复用：不删除、不触碰既有内容
        raise UnsafeStoreError(
            "拒绝触碰工作目录外的非空存储路径：%s\n"
            "修正：把 store_dir/db_path 配到 work_dir 内的隔离子目录"
            "（如 {work_dir}/mem_store），或确认复用现成存储时显式设 "
            "allow_existing_store=true（此时不会删除任何内容）。" % target)
    if kind == "dir":
        os.makedirs(target, exist_ok=True)
    else:
        parent = os.path.dirname(target)
        if parent:
            os.makedirs(parent, exist_ok=True)
    return target


def snapshot_dir_free(path):
    """兼容旧调用：无 work_dir 上下文时按 dir 准备（v1.1.0 起不再无条件 rmtree 任意路径）。"""
    return prepare_store(path, os.path.dirname(os.path.abspath(path)) or os.getcwd(),
                         allow_existing=False, kind="dir")
