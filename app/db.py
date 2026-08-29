import json
import sqlite3
from contextlib import contextmanager

from app.config import settings

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS subscriptions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'both',
  frequency TEXT NOT NULL DEFAULT '{"kind":"daily","time":"07:00"}',
  directions TEXT NOT NULL DEFAULT '[]',
  score_threshold INTEGER NOT NULL DEFAULT 35,
  max_papers INTEGER NOT NULL DEFAULT 30,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS papers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  canonical_key TEXT NOT NULL UNIQUE,
  arxiv_id TEXT,
  doi TEXT,
  title TEXT NOT NULL,
  title_zh TEXT,
  authors TEXT NOT NULL DEFAULT '[]',
  affiliations TEXT NOT NULL DEFAULT '[]',
  abstract TEXT,
  summary_zh TEXT,
  innovations TEXT,
  relevance_note TEXT,
  url_abs TEXT,
  url_pdf TEXT,
  categories TEXT NOT NULL DEFAULT '[]',
  source TEXT NOT NULL,
  published_at TEXT,
  first_seen_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  summarized_at TEXT,
  deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
  period_start TEXT NOT NULL,
  period_end TEXT NOT NULL,
  stats TEXT NOT NULL DEFAULT '{}',
  highlights TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS report_papers (
  report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
  paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  direction_name TEXT NOT NULL,
  score INTEGER NOT NULL,
  matched_keywords TEXT NOT NULL DEFAULT '[]',
  rank INTEGER NOT NULL,
  PRIMARY KEY (report_id, paper_id)
);

CREATE TABLE IF NOT EXISTS marks (
  paper_id INTEGER PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
  bookmarked INTEGER NOT NULL DEFAULT 0,
  is_read INTEGER NOT NULL DEFAULT 0,
  rating INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS keyword_expansions (
  subscription_id INTEGER NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
  direction_name TEXT NOT NULL,
  terms TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  PRIMARY KEY (subscription_id, direction_name)
);

CREATE TABLE IF NOT EXISTS paper_chats (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  messages TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
  content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS research_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  paper_id INTEGER REFERENCES papers(id) ON DELETE CASCADE,
  question TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'running',
  result TEXT,
  sources TEXT NOT NULL DEFAULT '[]',
  error TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
  title, title_zh, abstract, summary_zh, authors,
  content='papers', content_rowid='id', tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
  INSERT INTO papers_fts(rowid, title, title_zh, abstract, summary_zh, authors)
  VALUES (new.id, new.title, new.title_zh, new.abstract, new.summary_zh, new.authors);
END;

CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
  INSERT INTO papers_fts(papers_fts, rowid, title, title_zh, abstract, summary_zh, authors)
  VALUES ('delete', old.id, old.title, old.title_zh, old.abstract, old.summary_zh, old.authors);
END;

CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
  INSERT INTO papers_fts(papers_fts, rowid, title, title_zh, abstract, summary_zh, authors)
  VALUES ('delete', old.id, old.title, old.title_zh, old.abstract, old.summary_zh, old.authors);
  INSERT INTO papers_fts(rowid, title, title_zh, abstract, summary_zh, authors)
  VALUES (new.id, new.title, new.title_zh, new.abstract, new.summary_zh, new.authors);
END;
"""


def init_db() -> None:
    settings.resolved_db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)


def _migrate(conn) -> None:
    # papers 表补充 deleted_at 列（回收站软删除）
    paper_cols = {r["name"] for r in conn.execute("PRAGMA table_info(papers)")}
    if paper_cols and "deleted_at" not in paper_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN deleted_at TEXT")
    # papers 表补充 tags 列（调研来源等标签）
    if paper_cols and "tags" not in paper_cols:
        conn.execute("ALTER TABLE papers ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
    # notes 表补充 tags 列（AI 批量打标）
    note_cols = {r["name"] for r in conn.execute("PRAGMA table_info(notes)")}
    if note_cols and "tags" not in note_cols:
        conn.execute("ALTER TABLE notes ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'")
    # notes 表补充 kind 列（clip=划选收藏，manual=自己撰写）
    if note_cols and "kind" not in note_cols:
        conn.execute("ALTER TABLE notes ADD COLUMN kind TEXT NOT NULL DEFAULT 'clip'")
    # marks 表补充 rating 列（我的评级，0=未评，1-5 星）
    marks_cols = {r["name"] for r in conn.execute("PRAGMA table_info(marks)")}
    if marks_cols and "rating" not in marks_cols:
        conn.execute("ALTER TABLE marks ADD COLUMN rating INTEGER NOT NULL DEFAULT 0")
    # paper_chats v1（paper_id 为主键，每论文仅一个会话）→ v2（自增 id，多会话）
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(paper_chats)")}
    if not cols or "id" in cols:
        return
    conn.execute("ALTER TABLE paper_chats RENAME TO paper_chats_v1")
    conn.execute(
        "CREATE TABLE paper_chats ("
        " id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " paper_id INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,"
        " messages TEXT NOT NULL DEFAULT '[]',"
        " updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')))"
    )
    conn.execute(
        "INSERT INTO paper_chats (paper_id, messages, updated_at)"
        " SELECT paper_id, messages, updated_at FROM paper_chats_v1"
    )
    conn.execute("DROP TABLE paper_chats_v1")


@contextmanager
def connect():
    settings.resolved_db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.resolved_db_path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def loads(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default
