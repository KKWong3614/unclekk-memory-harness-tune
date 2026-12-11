"""B1 参考实现：文件+快照型适配器（验收 C-B2）。

记忆条目存文件；快照 = 每 session 复制一份状态 + 内容哈希指纹。
默认 backend=content-hash（纯标准库，零外部依赖）；若部署环境配置了版本管理
后端，可由适配器 JSON 的 diff.init.backend 切换 —— 本参考实现主路径**不执行**
任何版本管理命令（红线见 references/reference-implementations.md）。
"""
import hashlib
import json
import os

from ref_base import BaseAdapter, DeterministicScorer, prepare_store


class FileBackend:
    """文件快照：store/snapshots/<handle>.json + 内容哈希指纹。"""

    def __init__(self, store_dir, work_dir=None, allow_existing=False):
        self.store_dir = prepare_store(store_dir, work_dir, allow_existing, "dir")
        self.snap_dir = os.path.join(self.store_dir, "snapshots")
        os.makedirs(self.snap_dir, exist_ok=True)
        self._seq = 0
        self._index = {}

    @staticmethod
    def _fingerprint(items):
        return hashlib.sha256(
            json.dumps(sorted(items), ensure_ascii=False).encode("utf-8")).hexdigest()

    def snapshot(self, items, session_id):
        self._seq += 1
        handle = "snap-%03d-%s" % (self._seq, session_id)
        path = os.path.join(self.snap_dir, handle + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"session_id": session_id, "items": items,
                       "fingerprint": self._fingerprint(items)},
                      f, ensure_ascii=False, indent=1)
        self._index[handle] = {"fingerprint": self._fingerprint(items),
                               "session_id": session_id, "path": path}
        return handle

    def items_at(self, handle):
        with open(self._index[handle]["path"], encoding="utf-8") as f:
            return set(json.load(f)["items"])

    def diff(self, h1, h2):
        """内容哈希对比（快照 items 集合差，等价于最小版本 diff）。"""
        a, b = self.items_at(h1), self.items_at(h2)
        return {"added": sorted(b - a), "removed": sorted(a - b)}

    def fingerprint(self, handle):
        return self._index[handle]["fingerprint"]


class FileSnapshotAdapter(BaseAdapter):
    FORM = "B1-file-snapshot"

    def _make_backend(self):
        return FileBackend(self.init_cfg.get("store_dir")
                           or os.path.join(self.work_dir, "mem_store"),
                           work_dir=self.work_dir,
                           allow_existing=bool(self.init_cfg.get("allow_existing_store")))

    def _make_scorer(self):
        return DeterministicScorer()


# 契约自述（供 --purity-check / 文档）：
# 能力 = snapshot + diff + trace + edit + score；diff 为内容哈希，
# 未声明版本管理后端依赖。
