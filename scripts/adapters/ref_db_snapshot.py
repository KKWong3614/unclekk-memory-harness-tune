"""B2 参考实现：内存+DB 版本行型适配器（验收 C-B3）。

记忆条目存 SQLite；快照 = 自增 version 行 + 状态表（mem_state）+ 变更日志
（memory_change_log）。**无任何文件快照 / 版本管理后端依赖** —— 与 B1 形态完全不同，
但契约接口一致，用于证明通用性（只有 B1、B2 都通过才判「通用性 dogfood 通过」）。
仅用标准库 sqlite3。
"""
import hashlib
import json
import os
import sqlite3

from ref_base import BaseAdapter, DeterministicScorer, prepare_store


class DbBackend:
    """DB 版本行快照：version 自增 + 每快照状态 + 区间变更日志。"""

    def __init__(self, db_path, table="memory_items", version_col="version",
                 work_dir=None, allow_existing=False):
        self.db_path = prepare_store(db_path, work_dir, allow_existing, "file")
        self.table = table
        self.version_col = version_col
        self.conn = sqlite3.connect(db_path)
        cur = self.conn.cursor()
        cur.execute("CREATE TABLE %s (item TEXT UNIQUE, added_ver INT, "
                    "removed_ver INT)" % table)
        cur.execute("CREATE TABLE mem_state (handle TEXT, item TEXT, "
                    "PRIMARY KEY(handle, item))")
        cur.execute("CREATE TABLE memory_change_log (ver INT, session_id TEXT, "
                    "op TEXT, item TEXT)")
        cur.execute("CREATE TABLE mem_snapshots (handle TEXT PRIMARY KEY, "
                    "ver INT, session_id TEXT, fingerprint TEXT)")
        self.conn.commit()
        self._ver = 0
        self._handle2ver = {}
        self._handle2fp = {}

    @staticmethod
    def _fingerprint(items):
        blob = json.dumps(sorted(items), ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def snapshot(self, items, session_id):
        """留一个版本行（handle=v<ver>）+ 状态 + 变更日志（add/remove 区间）。

        变更日志记录相对上一版本（v{ver-1}）的增删；diff(h1,h2) 按版本区间查日志。
        """
        self._ver += 1
        ver = self._ver
        handle = "v%d" % ver
        cur = self.conn.cursor()
        cur.execute("DELETE FROM mem_state WHERE handle=?", (handle,))
        for it in items:
            cur.execute("INSERT INTO mem_state(handle,item) VALUES(?,?)",
                        (handle, it))
            row = cur.execute("SELECT 1 FROM %s WHERE item=?" % self.table,
                              (it,)).fetchone()
            if not row:
                cur.execute("INSERT INTO %s(item, added_ver) VALUES(?,?)"
                            % self.table, (it, ver))
        prev = set()
        if self._ver > 1:
            prev = self.items_at("v%d" % (ver - 1))
        for it in items:
            if it not in prev:
                cur.execute("INSERT INTO memory_change_log VALUES(?,?,?,?)",
                            (ver, session_id, "add", it))
        for it in prev - set(items):
            cur.execute("INSERT INTO memory_change_log VALUES(?,?,?,?)",
                        (ver, session_id, "remove", it))
            cur.execute("UPDATE %s SET removed_ver=? WHERE item=?" % self.table,
                        (ver, it))
        fp = self._fingerprint(items)
        cur.execute("INSERT INTO mem_snapshots VALUES(?,?,?,?)",
                    (handle, ver, session_id, fp))
        self.conn.commit()
        self._handle2ver[handle] = ver
        self._handle2fp[handle] = fp
        return handle

    def items_at(self, handle):
        cur = self.conn.cursor()
        return {r[0] for r in cur.execute(
            "SELECT item FROM mem_state WHERE handle=?", (handle,))}

    def diff(self, h1, h2):
        """按版本区间查变更日志（无文件快照、无版本管理后端）。"""
        v1, v2 = self._handle2ver[h1], self._handle2ver[h2]
        cur = self.conn.cursor()
        rows = cur.execute("SELECT op,item FROM memory_change_log "
                           "WHERE ver>? AND ver<=?", (v1, v2)).fetchall()
        added = sorted({i for op, i in rows if op == "add"})
        removed = sorted({i for op, i in rows if op == "remove"})
        return {"added": added, "removed": removed}

    def fingerprint(self, handle):
        return self._handle2fp.get(handle, "")


class DbSnapshotAdapter(BaseAdapter):
    FORM = "B2-db-snapshot"

    def _make_backend(self):
        return DbBackend(self.init_cfg.get("db_path")
                         or os.path.join(self.work_dir, "mem_store.sqlite"),
                         self.init_cfg.get("table", "memory_items"),
                         self.init_cfg.get("version_col", "version"),
                         work_dir=self.work_dir,
                         allow_existing=bool(self.init_cfg.get("allow_existing_store")))

    def _make_scorer(self):
        return DeterministicScorer()


# 契约自述（供 --purity-check / 文档）：
# 能力 = snapshot + diff + trace + edit + score；快照为 DB 版本行 + 变更日志，
# 无文件快照、无版本管理后端依赖。
