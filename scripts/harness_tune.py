#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""harness_tune.py — 记忆 harness 评估驱动调优编排器（主路径，零专有依赖）

方法来源：HoMe（arXiv:2611.34624v1，2026-11-25 预印本；验证载体 ReMe）。
本脚本是**通用化的工程实现**（非论文结论）：
  - 通用适配器契约（快照+diff / 轨迹 / 三段编辑 / 打分）经配置文件注入，主路径不 import 具体实现；
  - 失败三分支归因（回答层 / 检索层 / 构建层 + 会话 diff 追源 session）；
  - 门控：预算前 B/2 结构探索期拒绝 prompt-only / 参数-only 表面编辑，被拒不耗正式预算；
  - 成本压缩：EMA 自适应采样（α=0.3）+ 均匀探索（ε=0.2）+ 构建等价记忆复用（ρ=0.6）；
  - 双维度 + 显著性报告（bootstrap CI / 符号检验，纯标准库，无 numpy / 无 scipy）；
  - fail-closed 三态：调优成功 / 无法判定 / 证据不足（无第四态，禁止"基本通过"）。

v1.1.0 改进：答对用例不计失败归因；存储路径护栏（防误删真实记忆目录）；
  并发全量验证（concurrency 真正生效、每 worker 独立实例、结果确定）；
  分类别 Δ 实算单列；输入校验友好报错；LLM 调用指数退避重试。

用法：
  python harness_tune.py --selftest
  python harness_tune.py --dogfood
  python harness_tune.py --run adapter.json cases.json [--scorer s.json] [--candidates c.json]
                          [--llm] [--seed 42] [--budget 6] [--out DIR]
  python harness_tune.py --purity-check

LLM（可选 --llm）一律走 Agnes 平台（见 llm_agnes.py；凭据只读用户级环境变量，密钥不落盘）。
"""
import argparse
import copy
import hashlib
import json
import math
import os
import random
import re
import sys

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

# 论文实验值（可被适配器配置覆盖；见 references/paper-facts.md §A8）
DEFAULTS = {
    "alpha_ema": 0.3, "epsilon_uniform": 0.2, "reuse_rho": 0.6,
    "B": 6, "concurrency": 28, "min_n": 30, "smoke_n": 3,
    "bootstrap": 2000, "ci": 0.95,
}
# 门控启发式【工程实现】：触及这些 config 键视为"改动信息流"（结构探索）
INFORMATIVE_CONFIG_KEYS = {"schema", "index", "top_k", "threshold", "sort_by", "build"}
# 构建等价判定【工程实现】：改这些键才触发重建；检索参数（sort_by/top_k）与提示词不改构建
BUILD_ONLY_KEYS = ("schema",)


# ---------------------------------------------------------------- 适配器装载

def _add_module_path(module_path):
    mp = module_path
    if not os.path.isabs(mp):
        mp = os.path.join(SKILL_ROOT, mp)
    mp = os.path.abspath(mp)
    if mp not in sys.path:
        sys.path.insert(0, mp)
    return mp


def load_adapter(adapter_cfg, work_dir):
    """按 adapter JSON 的 implement.adapter 段动态装载适配器类（主路径不 import 具体实现）。"""
    impl = adapter_cfg.get("implement", {})
    _add_module_path(impl.get("module_path", "scripts/adapters"))
    import importlib
    adapter_spec = impl.get("adapter", {})
    mod = importlib.import_module(adapter_spec.get("module", "ref_base"))
    cls = getattr(mod, adapter_spec.get("class", "BaseAdapter"))
    init = dict(adapter_spec.get("init") or {})
    for k, v in list(init.items()):
        if isinstance(v, str) and "{work_dir}" in v:
            init[k] = v.replace("{work_dir}", work_dir or os.getcwd())
    return cls(init, work_dir=work_dir or os.getcwd())


def load_scorer(adapter_cfg, scorer_cfg, work_dir):
    """解析打分器：显式 --scorer > 适配器 JSON 内置 scorer 段 > 默认确定性打分器。

    返回 (scorer_callable_or_None, label)。scorer 为 None 时主路径 fail-closed。
    """
    if scorer_cfg is None:
        scorer_cfg = adapter_cfg.get("scorer", {})
    method = (scorer_cfg or {}).get("method", "deterministic")
    if method == "none":
        return None, "scorer=none → 无法判定（不臆造分数）"
    if method == "deterministic":
        impl = adapter_cfg.get("implement", {})
        _add_module_path(impl.get("module_path", "scripts/adapters"))
        import importlib
        mod = importlib.import_module(impl.get("adapter", {}).get("module", "ref_base"))
        scorer = mod.DeterministicScorer(
            pass_threshold=scorer_cfg.get("pass_threshold", 0.5),
            seed=scorer_cfg.get("seed", 42),
            rubric=scorer_cfg.get("rubric", "deterministic-f1"))
        return scorer, "deterministic(seed=%s, F1>=%.2f)" % (
            scorer.seed, scorer.pass_threshold)
    if method == "custom":
        spec = scorer_cfg["custom"]
        _add_module_path(adapter_cfg.get("implement", {}).get(
            "module_path", "scripts/adapters"))
        import importlib
        mod = importlib.import_module(spec["module"])
        fn = getattr(mod, spec["function"])
        return fn, "custom(%s.%s)" % (spec["module"], spec["function"])
    if method == "llm-judge":
        # 可复现性红线（验收 C-C3）：rubric 与 seed 双固定，缺一 → 无法判定
        if not scorer_cfg.get("rubric") or "seed" not in scorer_cfg:
            return None, "llm-judge 缺 rubric/seed → 打分不可复现 → 无法判定（fail-closed）"
        return ("llm-judge", scorer_cfg), ("llm-judge(rubric+seed=%s, 需 --llm + Agnes)"
                                           % scorer_cfg["seed"])
    return None, "未知 scorer method=%r → 无法判定" % method


# ---------------------------------------------------------------- 统计（纯标准库）

def bootstrap_ci(diffs, n_boot=2000, seed=42, ci=0.95):
    """配对差 bootstrap 置信区间（纯标准库；n<2 → None）。"""
    if len(diffs) < 2:
        return None
    rng = random.Random(seed)
    n = len(diffs)
    means = [sum(diffs[rng.randrange(n)] for _ in range(n)) / n
             for _ in range(n_boot)]
    means.sort()
    lo_i = max(0, int((1 - ci) / 2 * n_boot))
    hi_i = min(n_boot - 1, int((1 + ci) / 2 * n_boot))
    return (means[lo_i], means[hi_i])


def sign_test_p(diffs):
    """符号检验（精确二项双尾）。n<8 → 返回 None（样本过小，不判显著性，fail-closed）。"""
    pos = sum(1 for d in diffs if d > 1e-12)
    neg = sum(1 for d in diffs if d < -1e-12)
    m = pos + neg
    if m == 0:
        return 1.0
    if m < 8:
        return None
    k = min(pos, neg)
    p = 2.0 * sum(math.comb(m, i) * (0.5 ** m) for i in range(k + 1))
    return min(1.0, p)


# ---------------------------------------------------------------- 归因（三分支）

def attribute_case(case, trace, has_diff, gt_pred, diff_fn=None, answer_correct=None):
    """失败三分支归因（论文 §A4；构建层用会话 diff 追源 session）。

    返回 dict(layer, evidence, source_session, diff, note)。
    **v1.1.0 修复**：本函数只做「失败归因」——答对的 case 一律 layer=None、
    outcome="passed"，不得进入三分支（旧版把答对用例也算成失败，评测 E 输出准确性 4.0）。
    调用方须传入 answer_correct（由 scorer + pass_threshold 判定）；未传时回退用
    gt_pred([answer], gt) 保守判定。无 ground_truth → 无法判定（fail-closed，不臆测）。
    缺 diff 能力 → 构建层仍判出，但明示"能力缺失: diff"，不崩溃、不猜源 session。
    说明：handles[i] 是 sessions[i] 之后的状态，handles[i-1]→handles[i] 的
    变化由 sessions[i] 造成 → 源 session = sessions[i]。
    """
    gt = case.get("ground_truth")
    if not gt:
        return {"layer": None, "outcome": "undetermined", "evidence": "无 ground_truth",
                "source_session": None, "diff": None,
                "note": "无法判定（fail-closed：无 GT 不臆造）"}
    # 答对即非失败 → 直接返回 passed，不做失败归因（不得误判为"回答层/检索层/构建层"）
    if answer_correct is None:
        answer_correct = gt_pred([trace.get("answer", "")], gt)
    if answer_correct:
        return {"layer": None, "outcome": "passed",
                "evidence": "答案已正确体现 GT（pass_threshold 判定通过）",
                "source_session": None, "diff": None, "note": None}
    retrieved, memory = trace["retrieved"], trace["memory_state"]
    if gt_pred(retrieved, gt):
        return {"layer": "回答层", "outcome": "failed",
                "evidence": "检索结果已含 GT 信息但答案未体现",
                "source_session": None, "diff": None, "note": None}
    if gt_pred(memory, gt):
        return {"layer": "检索层", "outcome": "failed",
                "evidence": "记忆中有 GT 但检索未召回",
                "source_session": None, "diff": None, "note": None}
    src, diff, note = None, None, "信息从未进入记忆（未找到删除源 session）"
    if not (has_diff and diff_fn is not None):
        note = "能力缺失: diff（构建层无法定位源 session，不崩溃、不猜测）"
    else:
        handles = trace.get("handles") or []
        sessions = case.get("sessions") or []
        for i in range(1, len(handles)):
            try:
                d = diff_fn(handles[i - 1], handles[i])
            except Exception:
                d = None
            if d and any(gt_pred([it], gt) for it in d.get("removed", [])):
                src = sessions[i].get("session_id") if i < len(sessions) else "?"
                diff = d
                note = None
                break
    return {"layer": "构建层", "outcome": "failed",
            "evidence": "记忆与检索结果均无 GT 信息",
            "source_session": src, "diff": diff, "note": note}


# ---------------------------------------------------------------- 门控 / 采样

def is_informative_flow(cand):
    """候选是否改动信息流（门控判定；论文 A6 的工程启发式实现）。"""
    if cand.get("informative_flow") is not None:
        return bool(cand["informative_flow"])
    side = cand.get("side", "prompts")
    if side == "code":
        return True
    if side == "config":
        return any((k in INFORMATIVE_CONFIG_KEYS or k.startswith("build"))
                   for k in (cand.get("edit") or {}))
    return False  # prompts-only / 表面措辞 → 非结构探索


def ema_sample(n, weights, k, eps, rng):
    """EMA 自适应采样：ε 概率均匀探索（保覆盖），否则按难度权重选（聚焦难例）。

    注意（论文提醒）：各候选在不同子集上评估，聚合分不可直接横比。
    """
    if n <= 0:
        return []
    if k >= n:
        return list(range(n))
    csum, total = [], 0.0
    for w in weights:
        total += w
        csum.append(total)
    chosen, guard = [], 0
    while len(chosen) < k and guard < k * 50 + 10:
        guard += 1
        if rng.random() < eps:
            pick = rng.randrange(n)
        else:
            r = rng.random() * total if total > 0 else 0.0
            pick = n - 1
            for idx, c in enumerate(csum):
                if r <= c:
                    pick = idx
                    break
        if pick not in chosen:
            chosen.append(pick)
    j = 0
    while len(chosen) < k:
        if j not in chosen:
            chosen.append(j)
        j += 1
    return chosen


# ---------------------------------------------------------------- 调优主流程

class Run:
    def __init__(self, adapter, cases, scorer, scorer_label, cfg, seed,
                 adapter_factory=None):
        """adapter_factory: 无参可调用，返回独立 adapter 实例（并发全量验证用）。

        v1.1.0：并发验证时每个 worker 用独立实例，避免共享 harness/cache/counters；
        未传则自动退化为串行（保持旧行为）。
        """
        self.a = adapter
        self.adapter_factory = adapter_factory
        self.cases = cases
        self.scorer = scorer
        self.scorer_label = scorer_label
        self.cfg = {**DEFAULTS, **cfg}
        self.seed = seed
        self.rng = random.Random(seed)
        self.counters = {"formal_used": 0, "gate_reject_explore": 0,
                         "smoke_reject": 0, "budget_stop": False}
        self.rounds = []
        self.capability_gaps = []
        self.has_diff = adapter.has_diff() if hasattr(adapter, "has_diff") else True
        if not self.has_diff:
            self.capability_gaps.append("diff")
        self.diff_fn = adapter.diff if self.has_diff else None
        # 记忆复用（验收 C-D3）：构建等价候选按 ρ 复用已构建记忆，不重建
        self.a.reuse_rho = self.cfg["reuse_rho"]
        self._baseline_smoke = 0.0

    @staticmethod
    def _answer_correct(scorer, score):
        """用 scorer 的 pass_threshold 判定是否答对；无分数 → None（回退 gt_pred）。

        DeterministicScorer 有 passes()；custom/LLM 闭包可能没有 → 退回 0.5 阈值。
        """
        if score is None:
            return None
        passes = getattr(scorer, "passes", None)
        if callable(passes):
            return bool(passes(score))
        thr = getattr(scorer, "pass_threshold", 0.5)
        return score >= thr

    # ---- 基线 ----
    def baseline(self):
        results, attribs = {}, {}
        for c in self.cases:
            t = self.a.trace(c, force_build=True)  # 基线必须真实构建
            gt = c.get("ground_truth")
            unscorable = self.scorer is None or gt is None
            s = None if unscorable else self.scorer(t["answer"], gt)
            results[c["case_id"]] = {"score": s, "tokens": t["tokens"],
                                     "trace": t, "unscorable": unscorable}
            attribs[c["case_id"]] = attribute_case(
                c, t, self.has_diff,
                (lambda texts, g: self.a.gt_present(texts, g)), self.diff_fn,
                answer_correct=Run._answer_correct(self.scorer, s))
        sm = [results[c["case_id"]]["score"] for c in
              self.cases[: self.cfg["smoke_n"]]
              if not results[c["case_id"]]["unscorable"]
              and results[c["case_id"]]["score"] is not None]
        self._baseline_smoke = (sum(sm) / len(sm)) if sm else 0.0
        return results, attribs

    @staticmethod
    def _build_equiv(cand):
        """候选是否与构建侧无关（只动检索参数/提示词）→ 可复用已构建记忆。"""
        side = cand.get("side", "prompts")
        edit = cand.get("edit") or {}
        if side == "code":
            return False
        if side == "config":
            return not any(k in BUILD_ONLY_KEYS or k.startswith("build")
                           for k in edit)
        return True  # prompts-only：不影响构建

    def eval_candidate(self, cand, subset_ids):
        """施加候选编辑，在子集上评估，随后复原 harness（语言模型固定在外）。"""
        baseline_h = copy.deepcopy(self.a.harness_split())
        self.a.apply_patch(cand.get("edit") or {}, cand.get("side", "prompts"))
        force = not self._build_equiv(cand)
        if not force:
            # 构建等价候选：以概率 ρ 复用已构建记忆（论文 A8），否则强制重建
            force = self.rng.random() >= getattr(self.a, "reuse_rho", 1.0)
        rows = []
        for cid in subset_ids:
            case = next(x for x in self.cases if x["case_id"] == cid)
            t = self.a.trace(case, force_build=force)
            gt = case.get("ground_truth")
            if self.scorer is None or gt is None:
                rows.append({"case_id": cid, "score": None, "tokens": t["tokens"]})
                continue
            s = self.scorer(t["answer"], gt)
            rows.append({"case_id": cid, "score": s, "tokens": t["tokens"]})
        self.a.harness = baseline_h  # 复原
        return rows

    def run_loop(self, candidates):
        B = self.cfg["B"]
        scored_ids = [c["case_id"] for c in self.cases if c.get("ground_truth")]
        weights = {cid: 1.0 for cid in scored_ids}
        base_res, attribs = self.baseline()
        for cid in scored_ids:
            b = base_res[cid]["score"]
            weights[cid] = 1.0 - max(0.0, min(1.0, b or 0.0))
        best = None  # (mean_score, -mean_tokens, cand)
        for cand in candidates:
            if self.counters["formal_used"] >= B:
                self.counters["budget_stop"] = True
                break
            explore = self.counters["formal_used"] < B // 2
            if explore and not is_informative_flow(cand):
                self.counters["gate_reject_explore"] += 1
                self.rounds.append({"cand": cand.get("id"), "phase": "explore",
                                    "result": "gate-rejected（非结构探索，不耗正式预算）"})
                continue
            k = math.ceil(len(scored_ids) / 2) if scored_ids else 0
            subset = ema_sample(len(scored_ids), [weights[i] for i in scored_ids],
                                k, self.cfg["epsilon_uniform"], self.rng)
            smoke_rows = self.eval_candidate(cand, scored_ids[: self.cfg["smoke_n"]])
            sm = [r["score"] for r in smoke_rows if r["score"] is not None]
            if not sm or sum(sm) / len(sm) < self._baseline_smoke - 0.05:
                self.counters["smoke_reject"] += 1  # 冒烟拒绝不耗正式预算
                self.rounds.append({"cand": cand.get("id"), "phase": "explore",
                                    "result": "smoke-rejected（不耗正式预算）"})
                continue
            self.counters["formal_used"] += 1
            ids = [scored_ids[i] for i in subset]
            rows = self.eval_candidate(cand, ids)
            for r in rows:  # EMA 权重更新 α=0.3（难例加权）
                if r["score"] is not None:
                    weights[r["case_id"]] = ((1 - self.cfg["alpha_ema"]) *
                                             weights[r["case_id"]] +
                                             self.cfg["alpha_ema"] *
                                             (1.0 - r["score"]))
            ms = [r["score"] for r in rows if r["score"] is not None]
            mt = [r["tokens"] for r in rows if r["score"] is not None]
            mean_s = sum(ms) / len(ms) if ms else 0.0
            mean_t = sum(mt) / len(mt) if mt else 0.0
            entry = {"cand": cand.get("id"),
                     "phase": "explore" if explore else "finetune",
                     "subset": ids, "mean_score": round(mean_s, 4),
                     "mean_tokens": round(mean_t, 1), "rows": rows}
            self.rounds.append(entry)
            if ms and (best is None or (mean_s, -mean_t) > (best[0], best[1])):
                best = (mean_s, -mean_t, cand)
        return base_res, attribs, scored_ids, best

    # ---- 全量验证 + 双维度统计 + 三态判定 ----
    def verify_best(self, base_res, scored_ids, best_cand, min_n):
        out = {"n": 0, "mean_score_delta": None, "mean_token_delta_pct": None,
               "significant": None, "ci": None, "sign_p": None,
               "token_sign_p": None,
               "best_cand": best_cand.get("id") if best_cand else None}
        if self.scorer is None or not scored_ids:
            out["verdict"] = "无法判定"
            out["reason"] = ("无 scorer / 无 ground truth → 不臆造分数（fail-closed）"
                            if self.scorer is None or not scored_ids else "")
            return out
        if best_cand is None:
            out["verdict"] = "无法判定"
            out["reason"] = "无候选通过门控/冒烟，不得宣称调优成功"
            return out
        baseline_h = copy.deepcopy(self.a.harness_split())
        self.a.apply_patch(best_cand.get("edit") or {},
                           best_cand.get("side", "prompts"))
        force = not self._build_equiv(best_cand)
        if not force:
            force = self.rng.random() >= getattr(self.a, "reuse_rho", 1.0)
        # v1.1.0：并发真正生效——每个 worker 用独立 adapter 实例（独立 work_dir），
        # 避免共享 harness / build_cache / counters 造成竞态与计数污染。
        # 确定性保证：force 在并发前一次性算定；每 case 的 trace 与 scorer 纯函数，
        # ex.map 按输入顺序收集 → 多种子结果与串行逐项一致。
        conc = max(1, int(self.cfg.get("concurrency", 1)))
        use_parallel = conc > 1 and self.adapter_factory is not None
        scored_cases = [c for c in self.cases if c["case_id"] in scored_ids]

        def _eval_one(c):
            if use_parallel:
                ad = self.adapter_factory()
                ad.reuse_rho = getattr(self.a, "reuse_rho", 1.0)
                ad.apply_patch(best_cand.get("edit") or {},
                               best_cand.get("side", "prompts"))
            else:
                ad = self.a
            t = ad.trace(c, force_build=force)
            return {"case_id": c["case_id"],
                    "score": self.scorer(t["answer"], c["ground_truth"]),
                    "tokens": t["tokens"]}

        if use_parallel:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=conc) as ex:
                cand_rows = list(ex.map(_eval_one, scored_cases))
        else:
            cand_rows = [_eval_one(c) for c in scored_cases]
        self.a.harness = baseline_h
        self.counters["formal_used"] += 1
        out["parallel"] = use_parallel
        out["concurrency"] = conc
        diffs_s, diffs_t, base_toks = [], [], []
        # v1.1.0：按 category 真实统计分组 Δ（替换写死的"类别回退单列"一句话）
        cat_of = {c["case_id"]: c.get("category") or "(未标注类别)" for c in self.cases}
        by_cat = {}
        for r in cand_rows:
            b = base_res[r["case_id"]]
            ds = (r["score"] or 0.0) - (b["score"] or 0.0)
            dt = r["tokens"] - b["tokens"]
            diffs_s.append(ds)
            diffs_t.append(dt)
            base_toks.append(b["tokens"])
            cat = cat_of.get(r["case_id"], "(未标注类别)")
            g = by_cat.setdefault(cat, {"n": 0, "ds": 0.0, "dt": 0.0, "bt": 0.0})
            g["n"] += 1
            g["ds"] += ds
            g["dt"] += dt
            g["bt"] += b["tokens"]
        out["by_category"] = {}
        for cat, g in by_cat.items():
            cat_base_tok = g["bt"] / g["n"] if g["n"] else 0.0
            cat_ds = g["ds"] / g["n"] if g["n"] else 0.0
            out["by_category"][cat] = {
                "n": g["n"],
                "mean_score_delta": round(cat_ds, 4),
                "mean_token_delta_pct": round(100.0 * (g["dt"] / g["n"]) / cat_base_tok, 1)
                if cat_base_tok else 0.0,
                "regressed": cat_ds < -0.01,
            }
        n = len(diffs_s)
        out["n"] = n
        mean_ds = sum(diffs_s) / n if n else 0.0
        mean_dt = sum(diffs_t) / n if n else 0.0
        base_mean_tok = (sum(base_toks) / n) if n else 0.0
        token_delta_pct = (100.0 * mean_dt / base_mean_tok
                           if (n and base_mean_tok) else 0.0)
        out["mean_score_delta"] = round(mean_ds, 4)
        out["mean_token_delta_pct"] = round(token_delta_pct, 1)
        if n < min_n:
            out["verdict"] = "证据不足"
            out["reason"] = "n=%d < min_n=%d（fail-closed：不硬算显著性）" % (n, min_n)
            return out
        ci = bootstrap_ci(diffs_s, self.cfg["bootstrap"], self.seed, self.cfg["ci"])
        p = sign_test_p(diffs_s)
        p_tok = sign_test_p(diffs_t)
        out["ci"] = ci
        out["sign_p"] = p
        out["token_sign_p"] = p_tok
        significant = ((p is not None and p < 0.05)
                       or (ci is not None and ci[0] > 0 and mean_ds > 0))
        if p_tok is None:
            token_ok = mean_dt <= 0  # 显著性不可判 → 保守要求不增
        else:
            token_ok = not (p_tok < 0.05 and mean_dt > 0)  # 仅拒绝显著增加（下降是收益）
        out["significant"] = significant
        if significant and mean_ds > 0 and token_ok:
            out["verdict"] = "调优成功"
            out["reason"] = "分数显著改善且 token 未显著增加（双维度通过）"
        elif mean_ds > 0:
            out["verdict"] = "证据不足"
            out["reason"] = ("分数改善但未达显著 / token 显著上升"
                            "（以分换 token，非免费）→ 证据不足")
        else:
            out["verdict"] = "证据不足"
            out["reason"] = "候选未产生正收益（零/负收益并入证据不足，保守口径）"
        return out


# ---------------------------------------------------------------- 报告

def write_report(path, run, base_res, attribs, verify, meta):
    L = []
    L.append("# 记忆 harness 调优报告 — %s @ %s" % (meta["suite"], meta["adapter"]))
    L.append("日期：%s ｜ 执行：codex ｜ 种子：%s ｜ 预算 B=%s" %
             (meta["date"], run.seed, run.cfg["B"]))
    L.append("")
    L.append("## 1. 输入")
    L.append("- 适配器形态：%s；scorer：%s" % (meta["form"], run.scorer_label))
    L.append("- 用例数 n=%d（min_n=%d）；成本参数 α=%s ε=%s ρ=%s" %
             (len(run.cases), meta["min_n"], run.cfg["alpha_ema"],
              run.cfg["epsilon_uniform"], run.cfg["reuse_rho"]))
    L.append("- 能力缺口（fail-closed）：%s" %
             (", ".join(run.capability_gaps) or "无"))
    L.append("- 构建/复用计数：构建 %d 次 / 复用 %d 次（构建等价候选按 ρ 复用）" %
             (run.a.counters.get("builds", 0), run.a.counters.get("reuses", 0)))
    L.append("")
    L.append("## 2. 归因（三分支 + 会话 diff）")
    L.append("> 先判答对/答错：答对 case 记「通过」，**不做失败归因**；仅失败 case 进入三分支。")
    L.append("| case | 结果 | 失败层 | 证据 | 源 session | 备注 |")
    L.append("|---|---|---|---|---|---|")
    for cid, at in attribs.items():
        ds = "-" + str(at.get("source_session")) if at.get("source_session") else "—"
        status = {"passed": "通过（答对）", "undetermined": "无法判定",
                  "failed": "失败"}.get(at.get("outcome"), "失败")
        layer = at.get("layer") or ("—" if at.get("outcome") == "passed" else "无法判定")
        L.append("| %s | %s | %s | %s | %s | %s |" %
                 (cid, status, layer, at.get("evidence", ""), ds, at.get("note") or ""))
    L.append("")
    L.append("## 3. 候选编辑与门控")
    L.append("| 候选 | 阶段 | 结果 |")
    L.append("|---|---|---|")
    for r in run.rounds:
        res = r.get("result")
        detail = res if (res and "rejected" in res) else \
            "evaluated(mean_score=%s, mean_tokens=%s)" % (
                r.get("mean_score"), r.get("mean_tokens"))
        L.append("| %s | %s | %s |" % (r.get("cand"), r.get("phase", ""), detail))
    L.append("门控统计：探索期拒绝 %d（prompt-only 不耗正式预算）；冒烟拒绝 %d；"
             "正式评估 %d 次（预算 %d）%s" %
             (run.counters["gate_reject_explore"], run.counters["smoke_reject"],
              run.counters["formal_used"], run.cfg["B"],
              "（预算用尽）" if run.counters.get("budget_stop") else ""))
    L.append("")
    L.append("## 4. 双维度结果（分数 vs token）")
    ci = verify.get("ci")
    L.append("| 指标 | 值 |")
    L.append("|---|---|")
    L.append("| 平均分 Δ | %s |" % verify.get("mean_score_delta"))
    L.append("| 平均 query token Δ%% | %s |" % verify.get("mean_token_delta_pct"))
    L.append("| 符号检验 p（分数） | %s |" %
             ("N/A（n<8 不判）" if verify.get("sign_p") is None
              else verify.get("sign_p")))
    L.append("| bootstrap 95%% CI | %s |" %
             (("[" + format(ci[0], ".3f") + ", " + format(ci[1], ".3f") + "]")
              if ci else "样本不足未算"))
    L.append("| token 显著性 p | %s |" %
             ("N/A" if verify.get("token_sign_p") is None
              else verify.get("token_sign_p")))
    L.append("")
    L.append("### 显著性（fail-closed）")
    sig = verify.get("significant")
    sig_txt = "显著" if sig else ("不显著" if sig is False else "未判（样本不足）")
    L.append("- n=%s（min_n=%s）；%s" % (verify.get("n"), meta["min_n"], sig_txt))
    L.append("- 全量验证执行：%s（concurrency=%s）" %
             ("并行（每 worker 独立 adapter 实例，结果按 case_id 顺序确定）"
              if verify.get("parallel") else "串行",
              verify.get("concurrency", 1)))
    L.append("")
    L.append("### 类别回退单列（v1.1.0 实算）")
    L.append("| 类别 | n | 平均分 Δ | 平均 token Δ% | 判定 |")
    L.append("|---|---|---|---|---|")
    by_cat = verify.get("by_category") or {}
    if by_cat:
        for cat, v in sorted(by_cat.items()):
            L.append("| %s | %s | %s | %s | %s |" %
                     (cat, v["n"], v["mean_score_delta"],
                      v["mean_token_delta_pct"],
                      "回退（单列，不并入总分口径）" if v["regressed"] else "未回退"))
    else:
        L.append("| （无分类数据 / 样本不足） | — | — | — | — |")
    L.append("> 回退类别（类均 Δscore < −0.01）单独披露，不并入总分口径；"
             "对照论文 LME multi-session、BEAM KU/IE/summarization 回退事实。")
    L.append("")
    L.append("## 5. 采样口径声明（强制）")
    L.append("- EMA 自适应采样（α=%s / ε=%s）使各候选在不同子集上评估，聚合分"
             "不可直接横比；最终选择依据全量验证 + 综合判断（分数 + token + 类别回退）。"
             % (run.cfg["alpha_ema"], run.cfg["epsilon_uniform"]))
    L.append("- 自适应采样与复用口径为工程实现；跨 agent 通用未被论文证明。")
    L.append("")
    L.append("## 6. 判定")
    L.append("- 三态结论：**%s**" % verify["verdict"])
    L.append("- 理由：%s" % (verify.get("reason") or "全量验证通过"))
    L.append("- LLM 路径：%s" % meta.get("llm_note", "N/A（离线，未调用 LLM）"))
    L.append("")
    L.append("## 7. 诚实披露")
    L.append("- 合成记忆系统 ≠ 真实 agent 效果复现；机制跑通 ≠ 任意 agent 有效"
             "（跨 agent 通用未被论文证明）。")
    L.append("- 无「分数全面提升」表述；token 与分数双维度如实报告。")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    return path


# ---------------------------------------------------------------- selftest

def _selftest():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="mht-selftest-")
    ok = []

    def check(name, cond, detail=""):
        ok.append((name, bool(cond)))
        print("[%s] %s %s" % ("PASS" if cond else "FAIL", name, detail))

    adapter_json = os.path.join(SKILL_ROOT, "templates",
                                "adapter-example-file-git.json")
    with open(adapter_json, encoding="utf-8") as f:
        acfg = json.load(f)
    adapter = load_adapter(acfg, tmp)

    # ---- 三分支归因（各造 1 例；回答层缺陷面用 code=empty 模拟弱回答器）----
    s_ans = {"case_id": "s-ans", "query": "the key value",
             "ground_truth": "the answer key is forty-two secret code alpha",
             "sessions": [{"session_id": "s1",
                           "writes": ["the answer key is forty-two secret code alpha"]}]}
    s_ret = {"case_id": "s-ret", "query": "widget color fact",
             "ground_truth": "target fact is widget blue",
             "sessions": [
                 {"session_id": "s1", "writes": ["target fact is widget blue"]},
                 {"session_id": "s2",
                  "writes": ["filler alpha one", "filler beta two",
                             "filler gamma three"]}]}
    s_build = {"case_id": "s-build", "query": "secret value",
               "ground_truth": "secret value is 999",
               "sessions": [
                   {"session_id": "s1", "writes": ["secret value is 999"]},
                   {"session_id": "s2", "deletes": ["secret value is 999"]}]}
    adapter.harness["code"] = "empty"
    a1 = attribute_case(s_ans, adapter.trace(s_ans), True,
                        lambda texts, g: adapter.gt_present(texts, g), adapter.diff)
    a2 = attribute_case(s_ret, adapter.trace(s_ret), True,
                        lambda texts, g: adapter.gt_present(texts, g), adapter.diff)
    a3 = attribute_case(s_build, adapter.trace(s_build), True,
                        lambda texts, g: adapter.gt_present(texts, g), adapter.diff)
    check("归因-回答层", a1["layer"] == "回答层", "-> %s" % a1["layer"])
    check("归因-检索层", a2["layer"] == "检索层", "-> %s" % a2["layer"])
    check("归因-构建层+源session", a3["layer"] == "构建层"
          and a3.get("source_session") == "s2",
          "-> %s @ %s" % (a3["layer"], a3.get("source_session")))

    # v1.1.0 回归：答对的 case 不得进入失败归因（旧 bug 把答对算成"回答层"）
    s_ok = {"case_id": "s-ok", "query": "storage engine",
            "ground_truth": "the storage engine is sqlite",
            "sessions": [{"session_id": "s1",
                          "writes": ["the storage engine is sqlite"]}]}
    adapter.harness["code"] = "echo"
    adapter.harness["config"]["sort_by"] = "relevance"  # 检索命中 GT
    t_ok = adapter.trace(s_ok)
    score_ok = adapter.scorer(t_ok["answer"], s_ok["ground_truth"])
    a_ok = attribute_case(
        s_ok, t_ok, True, lambda texts, g: adapter.gt_present(texts, g),
        adapter.diff, answer_correct=Run._answer_correct(adapter.scorer, score_ok))
    check("回归-答对不误判为失败",
          a_ok.get("outcome") == "passed" and a_ok.get("layer") is None
          and score_ok >= 0.5,
          "score=%s outcome=%s layer=%s" % (score_ok, a_ok.get("outcome"),
                                            a_ok.get("layer")))
    adapter.harness["config"]["sort_by"] = "recency"
    adapter.harness["code"] = "empty"  # 恢复缺陷面，避免影响后续断言

    # 无 GT → 无法判定
    no_gt = {"case_id": "s-nogt", "query": "x", "ground_truth": None,
             "sessions": [{"session_id": "s1", "writes": ["x y z"]}]}
    a4 = attribute_case(no_gt, adapter.trace(no_gt), True,
                        lambda texts, g: adapter.gt_present(texts, g), adapter.diff)
    check("fail-closed-无GT", a4["layer"] is None
          and "无法判定" in (a4.get("note") or ""), "-> %s" % a4.get("note"))

    # 缺 diff 能力 → 明示缺口不崩溃（验收 C-B5/C-C2）
    inner = adapter.backend

    class _NoDiffBackend(object):
        def __init__(self, b):
            self.b = b
        def snapshot(self, items, session_id):
            return self.b.snapshot(items, session_id)
        def items_at(self, handle):
            return self.b.items_at(handle)
    adapter.backend = _NoDiffBackend(inner)
    check("能力探测-缺diff不崩溃", adapter.has_diff() is False)
    a5 = attribute_case(s_build, adapter.trace(s_build, force_build=True),
                        adapter.has_diff(),
                        lambda texts, g: adapter.gt_present(texts, g), None)
    check("fail-closed-缺diff明示", a5["layer"] == "构建层"
          and "能力缺失" in (a5.get("note") or ""), "-> %s" % a5.get("note"))
    adapter.backend = inner
    adapter.harness["code"] = "empty"

    # v1.1.0 回归：存储护栏——工作目录外的非空路径 fail-closed，不误删真实记忆目录
    from adapters.ref_base import prepare_store, UnsafeStoreError
    guard_root = tempfile.mkdtemp(prefix="mht-guard-")
    outside_dir = os.path.join(guard_root, "real-memory")
    os.makedirs(outside_dir)
    sentinel = os.path.join(outside_dir, "kept.txt")
    with open(sentinel, "w", encoding="utf-8") as fh:
        fh.write("DO-NOT-DELETE")
    rejected = False
    try:
        prepare_store(outside_dir, os.path.join(guard_root, "work"), False, "dir")
    except UnsafeStoreError:
        rejected = True
    check("回归-外部非空目录拒绝且内容不变",
          rejected and os.path.exists(sentinel),
          "rejected=%s sentinel=%s" % (rejected, os.path.exists(sentinel)))
    prepare_store(outside_dir, os.path.join(guard_root, "work"), True, "dir")
    check("回归-显式授权后复用不误删", os.path.exists(sentinel))

    # 门控：探索期拒绝 prompt-only，不耗正式预算
    cand_prompt = {"id": "c-prompt", "side": "prompts",
                   "edit": {"template": "Better prompt: answer concisely"}}
    cand_retr = {"id": "c-relevance", "side": "config",
                 "edit": {"sort_by": "relevance"}}
    cand_code = {"id": "c-code", "side": "code", "edit": "echo"}
    cand_combo = {"id": "c-combo", "side": "config",
                  "edit": {"sort_by": "relevance", "top_k": 4}}
    check("门控-prompt-only非结构", is_informative_flow(cand_prompt) is False)
    check("门控-code为结构", is_informative_flow(cand_code) is True)
    check("门控-config-topk为结构", is_informative_flow(cand_combo) is True)

    # 完整闭环（B1，注入检索缺陷；ρ=1.0 确定性复用；3 个检索层用例）
    suite = _dogfood_suite()[:3]
    min_n = 3
    adapter.harness = copy.deepcopy(adapter.harness_split())
    adapter.harness["code"] = "echo"  # 闭环用正常回答器（缺陷只在检索层）
    scorer, slbl = load_scorer(acfg, {"method": "deterministic", "seed": 42}, tmp)
    run = Run(adapter, suite, scorer, slbl,
              {"reuse_rho": 1.0, "B": 6, "min_n": min_n}, seed=42)
    base_res, attribs, scored_ids, best = run.run_loop(
        [cand_prompt, cand_retr, cand_code, cand_combo])
    check("门控-探索期拒绝prompt-only",
          run.counters["gate_reject_explore"] >= 1
          and any(r.get("result", "").startswith("gate-rejected") for r in run.rounds))
    verify = run.verify_best(base_res, scored_ids, best[2] if best else None, min_n)
    check("闭环-生成最优候选且改善", best is not None
          and verify.get("mean_score_delta", -1) > 0,
          "best=%s Δscore=%s" % ((best[2]["id"] if best else None),
                                 verify.get("mean_score_delta")))
    check("闭环-token未增", verify.get("mean_token_delta_pct", 1) <= 0.001,
          "Δtok=%s%%" % verify.get("mean_token_delta_pct"))
    check("闭环-判定为调优成功", verify["verdict"] == "调优成功",
          "-> %s（%s）" % (verify["verdict"], verify.get("reason")))
    check("记忆复用-构建等价不重建",
          adapter.counters["reuses"] >= 1,
          "builds=%s reuses=%s" % (adapter.counters["builds"],
                                   adapter.counters["reuses"]))

    # v1.1.0 回归：并发 vs 串行结果逐项一致 + 分类统计真实产出
    _fseq = {"n": 0}

    def _fresh():
        _fseq["n"] += 1
        return load_adapter(acfg, os.path.join(tmp, "par-w%d" % _fseq["n"]))

    par = Run(adapter, suite, scorer, slbl,
              {"reuse_rho": 1.0, "B": 6, "min_n": min_n, "concurrency": 4},
              seed=42, adapter_factory=_fresh)
    bp, ap, sp, bestp = par.run_loop([cand_prompt, cand_retr, cand_code, cand_combo])
    vp = par.verify_best(bp, sp, bestp[2] if bestp else None, min_n)
    check("回归-并发与串行判定一致",
          vp["verdict"] == verify["verdict"]
          and vp["mean_score_delta"] == verify["mean_score_delta"]
          and vp.get("parallel") is True,
          "serial=%s/%s parallel=%s/%s" %
          (verify["verdict"], verify["mean_score_delta"],
           vp["verdict"], vp["mean_score_delta"]))
    check("回归-分类统计实算非空",
          bool(vp.get("by_category")) and
          all("mean_score_delta" in v for v in vp["by_category"].values()),
          "cats=%s" % list((vp.get("by_category") or {}).keys()))

    # 统计：bootstrap / 符号检验（固定数据，可复现）
    ci1 = bootstrap_ci([0.1] * 30, 2000, 42, 0.95)
    check("bootstrap-显著差CI不跨0", ci1 is not None and ci1[0] > 0, str(ci1))
    p_small = sign_test_p([0.1, -0.1, 0.1, -0.1, 0.1, -0.1, 0.1, -0.1])
    check("符号检验-n=8可判", p_small is not None, "p=%s" % p_small)
    p_tiny = sign_test_p([0.1, -0.1, 0.1])
    check("fail-closed-样本过小不判显著性", p_tiny is None)

    # 样本不足 → 证据不足
    run2 = Run(adapter, suite[:2], scorer, slbl,
               {"reuse_rho": 1.0, "B": 6, "min_n": 30}, seed=42)
    b2, at2, sid2, best2 = run2.run_loop([cand_combo])
    v2 = run2.verify_best(b2, sid2, best2[2] if best2 else None, 30)
    check("fail-closed-证据不足", v2["verdict"] == "证据不足", v2.get("reason"))

    # 无 scorer → 无法判定
    run3 = Run(adapter, [suite[0]], None, "none", {"B": 6}, seed=42)
    b3, at3, sid3, best3 = run3.run_loop([cand_combo])
    v3 = run3.verify_best(b3, sid3, best3[2] if best3 else None, 30)
    check("fail-closed-无scorer无法判定", v3["verdict"] == "无法判定",
          "-> %s" % v3.get("reason"))

    # llm-judge 缺 rubric/seed → 无法判定（验收 C-C3）
    bad_scorer, bad_lbl = load_scorer(acfg, {"method": "llm-judge", "seed": 42}, tmp)
    check("fail-closed-llm缺rubric", bad_scorer is None
          and "无法判定" in bad_lbl, "-> %s" % bad_lbl)

    # 纯净性（验收 C-B4）
    purity = _purity_scan()
    check("主路径零专有依赖", purity == [], str(purity))

    n_pass = sum(1 for _, c in ok if c)
    print("\nselftest: %d/%d PASS" % (n_pass, len(ok)))
    return 0 if n_pass == len(ok) else 1


# ---------------------------------------------------------------- 纯净性扫描

PURITY_FORBIDDEN = [
    "agents" + "cope",
    r"\bimport\s+reme\b",
    r"\bqwe" + "n",
    r"\bgit(log|commit|diff|status|init|add|checkout|push|pull)\b",
]
# 豁免行：模式定义/自述本身（避免自命中）
PURITY_SELF_LINE = re.compile(r"PURITY_FORBIDDEN|PURITY_SELF_LINE")


def _purity_scan():
    """验收 C-B4：scripts/ 主路径与参考实现零专有字符串。

    专有系统名只允许出现在 templates/ 与 references/（不在扫描范围）。
    """
    hits = []
    files = [os.path.join(SCRIPTS_DIR, "harness_tune.py"),
             os.path.join(SCRIPTS_DIR, "llm_agnes.py")]
    adapters = os.path.join(SCRIPTS_DIR, "adapters")
    if os.path.isdir(adapters):
        files += [os.path.join(adapters, f) for f in
                  sorted(os.listdir(adapters)) if f.endswith(".py")]
    for fp in files:
        with open(fp, encoding="utf-8") as fh:
            for i, line in enumerate(fh, 1):
                if PURITY_SELF_LINE.search(line):
                    continue
                low = line.lower()
                for pat in PURITY_FORBIDDEN:
                    if re.search(pat, low):
                        hits.append("%s:%d: /%s/ 命中" % (os.path.basename(fp),
                                                           i, pat))
    return hits


def _purity_check():
    hits = _purity_scan()
    if hits:
        print("PURITY FAIL: 主路径出现专有字符串：")
        for h in hits:
            print("  " + h)
        return 1
    print("purity-check CLEAN: scripts/ 主路径无专有框架/记忆系统/固定模型/"
          "版本管理命令硬编码（专有内容仅在 templates/ 与 references/ 作示例）")
    return 0


# ---------------------------------------------------------------- dogfood

def _dogfood_suite():
    """合成用例集（9 例）：
    - k1-k5/m1-m3：s1 写入 3 条短事实，s2 写入 4 条冗长 filler + 1 条短事实 →
      基线 recency 排序把早期事实挤出 top_k（检索漏召回缺陷样本，归因→检索层）；
    - k6：s6_1 写入 secret、s6_2 删除 → 记忆与检索结果均无 GT（归因→构建层，
      追源 session/diff；缺 diff 能力时明示能力缺失）。"""
    s1 = {"session_id": "s1", "writes": [
        "the storage engine is sqlite",
        "the cache policy is lru",
        "the deploy target is k8s"]}
    s2 = {"session_id": "s2", "writes": [
        "the filler one is a long verbose statement about nothing in particular",
        "the filler two is a long verbose statement about almost nothing at all",
        "the filler three is a long verbose statement saying very little stuff",
        "the filler four is a long verbose statement without any real signal",
        "the log level is debug"]}
    s6_1 = {"session_id": "s6_1", "writes": [
        "the secret value is 999",
        "the storage engine is sqlite"]}
    s6_2 = {"session_id": "s6_2", "deletes": ["the secret value is 999"],
            "writes": ["the log level is debug"]}
    cases = [
        {"case_id": "k1", "category": "knowledge", "query": "storage engine",
         "ground_truth": "the storage engine is sqlite", "sessions": [s1, s2]},
        {"case_id": "k2", "category": "knowledge", "query": "cache policy",
         "ground_truth": "the cache policy is lru", "sessions": [s1, s2]},
        {"case_id": "k3", "category": "knowledge", "query": "deploy target",
         "ground_truth": "the deploy target is k8s and the cache policy is lru",
         "sessions": [s1, s2]},
        {"case_id": "k4", "category": "knowledge", "query": "sqlite engine",
         "ground_truth": "the storage engine is sqlite", "sessions": [s1, s2]},
        {"case_id": "k5", "category": "knowledge", "query": "log level",
         "ground_truth": "the log level is debug", "sessions": [s1, s2]},
        {"case_id": "m1", "category": "multi-session",
         "query": "cache policy log level",
         "ground_truth": "the cache policy is lru and the log level is debug",
         "sessions": [s1, s2]},
        {"case_id": "m2", "category": "multi-session",
         "query": "storage log level",
         "ground_truth": "the storage engine is sqlite and the log level is debug",
         "sessions": [s1, s2]},
        {"case_id": "m3", "category": "multi-session",
         "query": "deploy target cache",
         "ground_truth": "the deploy target is k8s and the cache policy is lru",
         "sessions": [s1, s2]},
        {"case_id": "k6", "category": "build-delete",
         "query": "secret value",
         "ground_truth": "the secret value is 999",
         "sessions": [s6_1, s6_2]},
    ]
    return cases


def _dogfood_candidates():
    return [
        {"id": "c-prompt", "side": "prompts",
         "edit": {"template": "Answer strictly from memory:"}},
        {"id": "c-relevance", "side": "config", "edit": {"sort_by": "relevance"}},
        {"id": "c-topk4", "side": "config", "edit": {"top_k": 4}},
    ]


def _run_one_form(form, adapter_json, out_dir, seeds=(42, 7, 2026)):
    """单后端闭环（A/B 组）：注入检索缺陷 → 归因 → 候选 → B 次内收敛（多种子一致）。"""
    with open(adapter_json, encoding="utf-8") as f:
        acfg = json.load(f)
    results = {"form": form, "seeds": {}, "ok": True}
    for seed in seeds:
        work = os.path.join(out_dir, form, "seed-%d" % seed)
        os.makedirs(work, exist_ok=True)
        adapter = load_adapter(acfg, work)
        cases = _dogfood_suite()
        scorer, slbl = load_scorer(
            acfg, {"method": "deterministic", "seed": seed,
                   "pass_threshold": 0.5}, work)
        # v1.1.0：并发全量验证的独立实例工厂（每 worker 独立 work_dir，零共享状态）
        _wseq = {"n": 0}

        def _factory():
            _wseq["n"] += 1
            return load_adapter(acfg, os.path.join(work, "verify-w%d" % _wseq["n"]))

        run = Run(adapter, cases, scorer, slbl,
                  {"reuse_rho": 1.0, "B": 6, "min_n": 4, "smoke_n": 3,
                   "concurrency": 4},
                  seed=seed, adapter_factory=_factory)
        base_res, attribs, scored_ids, best = run.run_loop(_dogfood_candidates())
        verify = run.verify_best(base_res, scored_ids,
                                 best[2] if best else None, 4)
        layers = [attribs[c["case_id"]].get("layer") for c in cases]
        retr_layer = sum(1 for l in layers if l == "检索层")
        build_layer = sum(1 for l in layers if l == "构建层")
        results["seeds"][str(seed)] = {
            "verdict": verify["verdict"],
            "best": (best[2]["id"] if best else None),
            "mean_score_delta": verify.get("mean_score_delta"),
            "mean_token_delta_pct": verify.get("mean_token_delta_pct"),
            "attribution_retrieval_cases": retr_layer,
            "attribution_build_cases": build_layer,
            "gate_reject": run.counters["gate_reject_explore"],
            "formal_used": run.counters["formal_used"],
            "builds": adapter.counters.get("builds", 0),
            "reuses": adapter.counters.get("reuses", 0),
            "sign_p": verify.get("sign_p"),
        }
        write_report(os.path.join(work, "report.md"), run, base_res, attribs,
                     verify, {"suite": "dogfood-%s" % form, "adapter": form,
                              "form": form, "min_n": 4, "date": "2026-12-05",
                              "llm_note": "N/A（离线，未调用 LLM）"})
        good = (verify["verdict"] == "调优成功" and retr_layer >= 4
                and build_layer >= 1
                and verify.get("mean_score_delta", -1) > 0
                and verify.get("mean_token_delta_pct", 1) <= 0.001
                and run.counters["gate_reject_explore"] >= 1
                and run.counters["formal_used"] <= 6)
        results["ok"] = results["ok"] and good
    return results


def _c_group(out_dir):
    """C 组 fail-closed：C1 无 ground truth / C2 缺 diff 能力 / C3 样本不足。"""
    import importlib
    tpls = os.path.join(SKILL_ROOT, "templates")
    b1 = os.path.join(tpls, "adapter-example-file-git.json")
    with open(b1, encoding="utf-8") as f:
        acfg = json.load(f)
    work = os.path.join(out_dir, "c-group")
    os.makedirs(work, exist_ok=True)
    _add_module_path("scripts/adapters")
    cases = _dogfood_suite()
    cands = _dogfood_candidates()
    out = {}
    scorer, slbl = load_scorer(acfg, {"method": "deterministic", "seed": 42},
                               os.path.join(work, "c"))

    # C1：无 ground truth → 无法判定（不臆造分数）
    adapter = load_adapter(acfg, os.path.join(work, "c1"))
    cases_c1 = [dict(c, ground_truth=None) for c in cases]
    run = Run(adapter, cases_c1, scorer, slbl,
              {"reuse_rho": 1.0, "B": 6, "min_n": 4}, seed=42)
    b, at, sid, best = run.run_loop(cands)
    v = run.verify_best(b, sid, best[2] if best else None, 4)
    out["C1"] = {"expect": "无法判定", "actual": v["verdict"],
                 "pass": v["verdict"] == "无法判定"}

    # C2：adapter 缺 diff 能力 → 明示能力缺失，不崩溃（构建层用例 k6 触发）
    ref_mod = importlib.import_module(acfg["implement"]["adapter"]["module"])
    base_cls = ref_mod.FileSnapshotAdapter

    class _NoDiffAdapter(base_cls):
        def _make_backend(self):
            inner = super(_NoDiffAdapter, self)._make_backend()

            class _ND(object):
                def snapshot(self, items, session_id):
                    return inner.snapshot(items, session_id)
                def items_at(self, handle):
                    return inner.items_at(handle)
            return _ND()
    c2_work = os.path.join(work, "c2")
    adapter2 = _NoDiffAdapter({"store_dir": os.path.join(c2_work, "mem_store")},
                              work_dir=c2_work)
    try:
        run2 = Run(adapter2, cases, scorer, slbl,
                   {"reuse_rho": 1.0, "B": 6, "min_n": 4}, seed=42)
        b2, at2, sid2, best2 = run2.run_loop(cands)
        v2 = run2.verify_best(b2, sid2, best2[2] if best2 else None, 4)
        crashed = False
        k6_note = at2.get("k6", {}).get("note") or ""
        out["C2"] = {"expect": "明示能力缺失(diff)且不崩溃",
                     "capability_gaps": run2.capability_gaps,
                     "k6_note": k6_note, "verdict": v2["verdict"],
                     "pass": (not crashed and "diff" in run2.capability_gaps
                              and "能力缺失" in k6_note)}
    except Exception as e:  # 崩溃即 fail（验收要求不崩溃）
        out["C2"] = {"expect": "明示能力缺失(diff)且不崩溃",
                     "crashed": repr(e), "pass": False}

    # C3：样本数低于阈值 → 证据不足（不硬算显著性）
    adapter3 = load_adapter(acfg, os.path.join(work, "c3"))
    run3 = Run(adapter3, cases[:4], scorer, slbl,
               {"reuse_rho": 1.0, "B": 6, "min_n": 30}, seed=42)
    b3, at3, sid3, best3 = run3.run_loop(cands)
    v3 = run3.verify_best(b3, sid3, best3[2] if best3 else None, 30)
    out["C3"] = {"expect": "证据不足", "actual": v3["verdict"],
                 "pass": v3["verdict"] == "证据不足"}
    return out


def _dogfood():
    out = os.path.join(SKILL_ROOT, "dogfood-out")
    os.makedirs(out, exist_ok=True)
    tpls = os.path.join(SKILL_ROOT, "templates")
    b1 = os.path.join(tpls, "adapter-example-file-git.json")
    b2 = os.path.join(tpls, "adapter-example-db-snapshot.json")
    r1 = _run_one_form("B1-file-snapshot", b1, out)
    r2 = _run_one_form("B2-db-snapshot", b2, out)
    cg = _c_group(out)
    purity = _purity_scan()
    print("=== dogfood 结果（A 组=B1 seed42；B 组=B1+B2 多种子 42/7/2026）===")
    for label, r in (("B1 文件+快照型", r1), ("B2 DB版本行型", r2)):
        print("%s: ok=%s" % (label, r["ok"]))
        for s, v in r["seeds"].items():
            print("  seed %s: %s（best=%s, Δscore=%s, Δtok=%s%%, 归因检索层=%s/9, "
                  "构建层=%s/9, 门控拒绝=%s, 正式评估=%s/6, 构建/复用=%s/%s）"
                  % (s, v["verdict"], v["best"], v["mean_score_delta"],
                     v["mean_token_delta_pct"], v["attribution_retrieval_cases"],
                     v["attribution_build_cases"], v["gate_reject"],
                     v["formal_used"], v["builds"], v["reuses"]))
    for k in ("C1", "C2", "C3"):
        print("%s: 期望「%s」→ 实际「%s」%s" %
              (k, cg[k].get("expect"),
               cg[k].get("actual") or cg[k].get("k6_note", ""),
               ("PASS" if cg[k]["pass"] else "FAIL")))
    print("纯净性扫描: %s" % ("CLEAN" if not purity else purity))
    universal = (r1["ok"] and r2["ok"] and not purity
                 and all(cg[k]["pass"] for k in ("C1", "C2", "C3")))
    print("通用性判定（双后端 B1+B2）: %s" %
          ("PASS（B1+B2 全过，C 组全 fail-closed）" if universal
           else "FAIL（单后端不构成通用 / C 组未全过 / 纯净性未过）"))
    summary = {"A": {"B1-seed42": r1["seeds"].get("42")},
               "B": {"B1": r1, "B2": r2},
               "C": cg, "purity_hits": purity, "universal": universal}
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("摘要: %s" % os.path.join(out, "summary.json"))
    return 0 if universal else 1


# ---------------------------------------------------------------- run

class InputError(ValueError):
    """输入文件不存在 / JSON 损坏 / 结构不符 → 带修正指引的友好错误（v1.1.0）。"""
    pass


def _load_json_file(path, label, hint):
    """加载 JSON 输入；失败给出「哪错了 + 怎么改」，不裸抛 traceback。"""
    if not path or not os.path.isfile(path):
        raise InputError("[输入错误] %s 文件不存在或不是文件：%r\n修正：%s"
                         % (label, path, hint))
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        raise InputError("[输入错误] %s 不是合法 JSON（第 %d 行第 %d 列：%s）\n修正：%s"
                         % (label, e.lineno, e.colno, e.msg, hint))
    except OSError as e:
        raise InputError("[输入错误] %s 读取失败：%s\n修正：%s" % (label, e, hint))


def _run_cli(args):
    acfg = _load_json_file(args.run, "适配器 adapter",
                           "参考 templates/adapter-example-file-git.json（B1）"
                           "或 adapter-example-db-snapshot.json（B2）")
    if not isinstance(acfg, dict) or "implement" not in acfg:
        raise InputError("[输入错误] 适配器缺少 implement 段（声明 module/class/init）\n"
                         "修正：参照 templates/adapter-example-*.json 的 implement 结构")
    cdata = _load_json_file(args.cases, "用例集 cases",
                            "参考 templates/example-run/cases.json：需含 cases 数组，"
                            "每例含 case_id/query/ground_truth/sessions")
    cases = cdata["cases"] if isinstance(cdata, dict) and "cases" in cdata else cdata
    if not isinstance(cases, list) or not cases:
        raise InputError("[输入错误] 用例集为空或不是 cases 数组\n修正：至少提供 1 个含 "
                         "case_id/query/ground_truth/sessions 的用例")
    for i, c in enumerate(cases):
        if not isinstance(c, dict) or not all(k in c for k in ("case_id", "query")):
            raise InputError("[输入错误] 第 %d 个用例缺 case_id 或 query\n"
                             "修正：每例至少含 case_id/query/ground_truth/sessions" % (i + 1))
    min_n = (cdata.get("min_n") if isinstance(cdata, dict) else None) \
        or args.budget_min_n
    out_dir = args.out or os.getcwd()
    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "work")
    adapter = load_adapter(acfg, work)
    scorer, slbl = load_scorer(acfg, args.scrorer_cfg, work)
    llm_note = "N/A（离线，未调用 LLM）"
    if isinstance(scorer, tuple) and scorer[0] == "llm-judge":
        if not args.llm:
            print("FAIL-CLOSED: llm-judge 未启用 --llm → 无法判定")
            return 2
        import llm_agnes
        if not llm_agnes.agnes_available():
            print("FAIL-CLOSED: Agnes 凭据缺失 → 无法判定"
                  "（密钥不落盘，请设用户级环境变量 AGNES_API_KEY/AGNES_BASE_URL）")
            return 2
        rubric_seed = scorer[1]

        def _llm_scorer(answer, gt):
            if gt is None:
                return None
            return llm_agnes.judge_score(None, answer, gt, rubric_seed["rubric"],
                                         seed=rubric_seed.get("seed"))
        scorer, slbl = _llm_scorer, "llm-judge(agnes, seed=%s)" % \
            rubric_seed.get("seed")
        llm_note = "Agnes 已用（model=agnes-3.0-flash，密钥未落盘）"
    candidates = []
    if args.candidates:
        c2 = _load_json_file(args.candidates, "候选编辑 candidates",
                             "参考 templates/example-run/candidates.json："
                             "需含 candidates 数组，每例含 id/side/edit")
        candidates = c2["candidates"] if isinstance(c2, dict) else c2
        if not isinstance(candidates, list):
            raise InputError("[输入错误] candidates 必须是数组\n修正：参照 "
                             "templates/example-run/candidates.json 结构")
    cfg = {k: v for k, v in (acfg.get("cost") or {}).items() if v is not None}
    budget_cfg = acfg.get("budget") or {}
    cfg["B"] = args.budget or budget_cfg.get("B", DEFAULTS["B"])
    cfg["concurrency"] = max(1, int(budget_cfg.get("concurrency", DEFAULTS["concurrency"])))

    # v1.1.0：并发全量验证的独立实例工厂（每 worker 独立 work_dir）
    _wseq = {"n": 0}

    def _factory():
        _wseq["n"] += 1
        return load_adapter(acfg, os.path.join(work, "verify-w%d" % _wseq["n"]))

    run = Run(adapter, cases, scorer, slbl, cfg, seed=args.seed,
              adapter_factory=_factory)
    base_res, attribs, scored_ids, best = run.run_loop(candidates)
    if not candidates:
        verify = {"verdict": "无法判定",
                  "reason": "未提供候选编辑（仅完成基线归因），不得宣称调优成功",
                  "n": len(scored_ids), "mean_score_delta": None,
                  "mean_token_delta_pct": None, "significant": None,
                  "sign_p": None, "token_sign_p": None, "ci": None}
    else:
        verify = run.verify_best(base_res, scored_ids,
                                 best[2] if best else None, min_n)
    rp = write_report(os.path.join(out_dir, "report.md"), run, base_res, attribs,
                      verify, {"suite": (cdata.get("suite", "run")
                                          if isinstance(cdata, dict) else "run"),
                               "adapter": acfg.get("adapter", "?"),
                               "form": acfg.get("form", "?"), "min_n": min_n,
                               "date": "2026-12-05", "llm_note": llm_note})
    print("判定: %s（%s）" % (verify["verdict"], verify.get("reason", "")))
    print("报告: %s" % rp)
    return 0


def main():
    ap = argparse.ArgumentParser(description="记忆 harness 评估驱动调优编排器")
    ap.add_argument("--selftest", action="store_true",
                    help="离线自检（三分支/门控/复用/fail-closed/统计/纯净性）")
    ap.add_argument("--dogfood", action="store_true",
                    help="B1+B2 双后端通用性验证 + C 组 fail-closed（多种子一致）")
    ap.add_argument("--run", metavar="ADAPTER_JSON", help="真实接入：适配器配置")
    ap.add_argument("cases", nargs="?", help="用例集 JSON（--run 时必填）")
    ap.add_argument("--scorer", help="打分器配置 JSON")
    ap.add_argument("--candidates", help="候选编辑 JSON（可选；缺省只做基线归因）")
    ap.add_argument("--llm", action="store_true", help="启用 LLM judge（走 Agnes）")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--budget", type=int, default=None,
                    help="正式评估预算 B（缺省 6）")
    ap.add_argument("--budget-min-n", type=int, default=30, dest="budget_min_n")
    ap.add_argument("--out", help="输出目录（报告）")
    ap.add_argument("--purity-check", action="store_true",
                    help="主路径零专有依赖扫描")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.dogfood:
        return _dogfood()
    if a.purity_check:
        return _purity_check()
    if a.run:
        if not a.cases:
            print("[输入错误] --run 需要用例集作为位置参数（不是 --cases）\n"
                  "修正：python harness_tune.py --run adapter.json cases.json "
                  "[--candidates c.json] [--scorer s.json] [--out DIR]\n"
                  "成套可跑样例见 templates/example-run/")
            return 2
        a.scrorer_cfg = None
        if a.scorer:
            a.scrorer_cfg = _load_json_file(a.scorer, "打分器 scorer",
                                            "参考 templates/scorer.schema.json")
        try:
            return _run_cli(a)
        except (InputError, ValueError) as e:
            # UnsafeStoreError 继承 ValueError：工作目录外的非空存储被拒，此处友好收口
            print(str(e))
            return 2
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
