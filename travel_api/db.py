# -*- coding: utf-8 -*-
"""SQLite 初始化与读写：qa_log / travel_facts / sessions 三张表。"""

import os
import sqlite3

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_SCHEMA_PATH = os.path.join(_BASE_DIR, "schema.sql")

# 桂林结构化事实种子数据（type: spot|transport|hotel；票价/时间以官方为准）
_SEED_FACTS = [
    ("桂林", "象鼻山", "spot", "以官方为准（约 06:30–21:30，季节性调整）", "以官方为准",
     "位于象山区滨江路两江四湖景区内，游玩约 1 小时"),
    ("桂林", "漓江", "spot", "以官方为准（游船分上午/下午班次）", "以官方为准",
     "精华段杨堤—兴坪，游船约 4 小时，竹筏约 1–2 小时"),
    ("桂林", "两江四湖", "spot", "以官方为准（夜游约 19:00 起）", "以官方为准",
     "夜游约 1.5–2 小时，日月双塔是标志景观"),
    ("桂林", "芦笛岩", "spot", "以官方为准（约 08:00–17:30）", "以官方为准",
     "位于秀峰区，溶洞游览约 1 小时"),
    ("桂林", "东西巷", "spot", "全天开放（店铺营业时间以实际为准）", "免费",
     "位于秀峰区靖江王城旁，历史街区，晚上逛更有氛围"),
    ("桂林", "龙脊梯田", "spot", "以官方为准（金坑大寨/平安寨分寨售票）", "以官方为准",
     "位于龙胜县，距市区约 2 小时车程，建议住一晚"),
    ("桂林", "阳朔", "spot", "全天开放（各景点单独收费）", "阳朔县城免费，项目另收费以官方为准",
     "西街、十里画廊、兴坪古镇，建议住 1–2 晚"),
    ("桂林", "遇龙河", "spot", "以官方为准（竹筏分段售票）", "以官方为准",
     "位于阳朔县，竹筏漂流约 1.5–2 小时，金龙桥—旧县段经典"),
    ("桂林", "两江机场", "transport", "全天", "—",
     "两江国际机场距市区约 30 公里，有机场大巴和出租车，班次与票价以官方为准"),
    ("桂林", "桂林北站", "transport", "全天", "—",
     "高铁主要停靠站，位于市区北侧，可乘公交/打车进市区，班次以官方为准"),
    ("桂林", "桂林站", "transport", "全天", "—",
     "位于市中心，去象鼻山、东西巷较近，班次以官方为准"),
    ("桂林", "桂林西站", "transport", "全天", "—",
     "离市区较远、班次相对少，购票时注意区分车站"),
]


class Database:
    """SQLite 访问封装：每次操作单独建连接，线程安全由 SQLite 自身保证。"""

    def __init__(self, db_path=None):
        """初始化数据库：建表，并在 travel_facts 为空时灌入桂林种子数据。"""
        self.db_path = db_path or os.environ.get("DB_PATH") or os.path.join(_BASE_DIR, "travel.db")
        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        self.init_schema()
        self._seed_facts()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def init_schema(self):
        """执行 schema.sql 建表（幂等）。"""
        with open(_SCHEMA_PATH, "r", encoding="utf-8") as f:
            script = f.read()
        conn = self._connect()
        try:
            conn.executescript(script)
            conn.commit()
        finally:
            conn.close()

    def _seed_facts(self):
        """travel_facts 为空时灌入种子数据，避免重启重复插入。"""
        conn = self._connect()
        try:
            count = conn.execute("SELECT COUNT(*) FROM travel_facts").fetchone()[0]
            if count == 0:
                conn.executemany(
                    "INSERT INTO travel_facts(city, name, type, open_time, ticket, note) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    _SEED_FACTS,
                )
                conn.commit()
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

    def match_fact(self, text):
        """在消息里匹配 travel_facts 中的名称（长名称优先），返回 dict 或 None。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT city, name, type, open_time, ticket, note FROM travel_facts "
                "WHERE instr(?, name) > 0 ORDER BY length(name) DESC LIMIT 1",
                (str(text or ""),),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()
