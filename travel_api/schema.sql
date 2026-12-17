-- travel_api 建表脚本：问答日志 / 结构化事实 / 会话摘要
CREATE TABLE IF NOT EXISTS qa_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  openid TEXT, message TEXT, reply TEXT, intent TEXT,
  latency_ms INTEGER, channel TEXT DEFAULT 'api',   -- wechat | api
  created_at TEXT DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS travel_facts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  city TEXT, name TEXT, type TEXT,       -- type: spot|transport|hotel
  open_time TEXT, ticket TEXT, note TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
  openid TEXT PRIMARY KEY, summary TEXT, state TEXT DEFAULT '', updated_at TEXT
);
