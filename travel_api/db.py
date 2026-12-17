# -*- coding: utf-8 -*-
"""SQLite 初始化与读写：qa_log / travel_facts / sessions 三张表。"""

import csv
import logging
import os
import re
import sqlite3

logger = logging.getLogger(__name__)

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SCHEMA_PATH = os.path.join(_BASE_DIR, "schema.sql")
_SEED_CSV = os.path.join(_BASE_DIR, "guilin-seed-facts.csv")

_CSV_FIELDS = ("city", "name", "type", "open_time", "ticket", "note")
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")
_ROUTE_SPLIT_RE = re.compile(r"→|->|到|至")


def _norm_text(text):
    """统一「→ / 至 / 到」写法，便于路线类名称（桂林→阳朔）匹配「桂林到阳朔」。"""
    return str(text or "").replace("→", "到").replace("->", "到").replace("至", "到")


def _match_score(name, text_norm):
    """判断事实名称是否匹配问题文本，返回匹配强度（0 表示不匹配）。"""
    name_norm = _norm_text(name).strip()
    if not name_norm:
        return 0
    if name_norm in text_norm:
        return 100 + len(name_norm)
    # 带括号后缀的名称用主名匹配，如「漓江游船（桂林→阳朔）」可用「漓江游船」匹配
    base = _PAREN_RE.sub("", name_norm).strip()
    if base and base != name_norm and base in text_norm:
        return 80 + len(base)
    # 路线型名称（桂林→阳朔 / 杨堤→兴坪竹筏）：端点都出现即算命中，如「桂林怎么去阳朔」
    if _ROUTE_SPLIT_RE.search(name_norm):
        parts = [p.strip() for p in _ROUTE_SPLIT_RE.split(name_norm) if p.strip()]
        if len(parts) >= 2 and all(p in text_norm for p in parts):
            return 50 + len(name_norm)
    return 0


def _load_seed_facts(csv_path=None):
    """从 CSV 读取桂林事实种子，返回 (city,name,type,open_time,ticket,note) 元组列表。"""
    path = csv_path or os.environ.get("SEED_FACTS_CSV") or _SEED_CSV
    if not os.path.isfile(path):
        logger.warning("种子事实 CSV 不存在，跳过同步: %s", path)
        return None
    rows = []
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for item in csv.DictReader(f):
            name = (item.get("name") or "").strip()
            if not name:
                continue
            rows.append(tuple((item.get(field) or "").strip() for field in _CSV_FIELDS))
    return rows


class Database:
    """SQLite 访问封装：每次操作单独建连接，线程安全由 SQLite 自身保证。"""

    def __init__(self, db_path=None):
        """初始化数据库：建表，并按 CSV 幂等同步 travel_facts。"""
        self.db_path = db_path or os.environ.get("DB_PATH") or os.path.join(_BASE_DIR, "travel.db")
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        self.init_schema()
        self._sync_facts()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def init_schema(self):
        """执行 schema.sql 建表（幂等），并给旧库补 sessions.state 列。"""
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as f:
            script = f.read()
        conn = self._connect()
        try:
            conn.executescript(script)
            columns = {row[1] for row in conn.execute("PRAGMA table_info(sessions)")}
            if "state" not in columns:
                conn.execute("ALTER TABLE sessions ADD COLUMN state TEXT DEFAULT ''")
            conn.commit()
        finally:
            conn.close()

    def _sync_facts(self):
        """按 CSV 全量同步 travel_facts：按 city+name 覆盖更新，CSV 里没有的旧行一并清掉。"""
        rows = _load_seed_facts()
        if rows is None:
            return
        conn = self._connect()
        try:
            with conn:
                conn.execute("DELETE FROM travel_facts")
                conn.executemany(
                    "INSERT INTO travel_facts(city, name, type, open_time, ticket, note) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    rows,
                )
        finally:
            conn.close()

    def ping(self):
        """健康检查：数据库可读写则返回 True。"""
        conn = self._connect()
        try:
            conn.execute("SELECT 1").fetchone()
            return True
        finally:
            conn.close()

    def insert_qa_log(self, openid, message, reply, intent, latency_ms, channel="api"):
        """写入一条问答日志。"""
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO qa_log(openid, message, reply, intent, latency_ms, channel) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (openid, message, reply, intent, int(latency_ms), channel),
            )
            conn.commit()
        finally:
            conn.close()

    def get_session(self, openid):
        """读取 openid 的最近对话摘要，没有返回空串。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT summary FROM sessions WHERE openid = ?", (openid,)
            ).fetchone()
            return row["summary"] if row else ""
        finally:
            conn.close()

    def save_session(self, openid, summary):
        """写入/更新 openid 的对话摘要。"""
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO sessions(openid, summary, updated_at) "
                "VALUES (?, ?, datetime('now','localtime')) "
                "ON CONFLICT(openid) DO UPDATE SET summary = excluded.summary, "
                "updated_at = excluded.updated_at",
                (openid, summary),
            )
            conn.commit()
        finally:
            conn.close()

    def get_session_state(self, openid):
        """读取 openid 的会话续答状态（JSON 文本），没有返回空串。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT state FROM sessions WHERE openid = ?", (openid,)
            ).fetchone()
            return (row["state"] or "") if row else ""
        finally:
            conn.close()

    def save_session_state(self, openid, state_text):
        """写入/更新 openid 的会话续答状态（不动 summary 列）。"""
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO sessions(openid, summary, state, updated_at) "
                "VALUES (?, '', ?, datetime('now','localtime')) "
                "ON CONFLICT(openid) DO UPDATE SET state = excluded.state, "
                "updated_at = excluded.updated_at",
                (openid, state_text),
            )
            conn.commit()
        finally:
            conn.close()

    def match_fact(self, text, prefer_transport=False):
        """匹配 travel_facts 中与问题最相关的一条事实，没有返回 None。

        支持名称子串、去括号主名、路线端点匹配；prefer_transport=True 时
        （「怎么去/怎么到/如何前往」类问路问题）优先在 type=transport 行里找，
        找不到再退回全部类型。
        """
        text_norm = _norm_text(text)
        conn = self._connect()
        try:
            rows = [
                dict(r) for r in conn.execute(
                    "SELECT city, name, type, open_time, ticket, note FROM travel_facts"
                )
            ]
        finally:
            conn.close()

        def _best(candidates):
            scored = []
            for row in candidates:
                score = _match_score(row["name"], text_norm)
                if score:
                    scored.append((score, row))
            if not scored:
                return None
            scored.sort(key=lambda item: item[0], reverse=True)
            return scored[0][1]

        if prefer_transport:
            hit = _best([r for r in rows if r["type"] == "transport"])
            if hit:
                return hit
        return _best(rows)
