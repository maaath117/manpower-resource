"""L6 持久化与审计，同一 SQLite 事务写业务状态和审计。"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(
  tenant TEXT NOT NULL, id TEXT NOT NULL, role TEXT NOT NULL, digest TEXT NOT NULL UNIQUE,
  active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(tenant,id), FOREIGN KEY(tenant) REFERENCES tenants(id)
);
CREATE TABLE IF NOT EXISTS projects(
  tenant TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, active_snapshot TEXT, last_failure TEXT,
  PRIMARY KEY(tenant,id), FOREIGN KEY(tenant) REFERENCES tenants(id)
);
CREATE TABLE IF NOT EXISTS snapshots(
  tenant TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL,
  received_at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(tenant,project,id),
  UNIQUE(tenant,project,revision), FOREIGN KEY(tenant,project) REFERENCES projects(tenant,id)
);
CREATE TABLE IF NOT EXISTS checklists(
  tenant TEXT NOT NULL, project TEXT NOT NULL, id TEXT NOT NULL, snapshot TEXT NOT NULL,
  row_no INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(tenant,project,id),
  UNIQUE(tenant,project,snapshot,row_no),
  FOREIGN KEY(tenant,project,snapshot) REFERENCES snapshots(tenant,project,id)
);
CREATE TABLE IF NOT EXISTS review_events(
  tenant TEXT NOT NULL, project TEXT NOT NULL, checklist TEXT NOT NULL,
  revision INTEGER NOT NULL, node TEXT NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY(tenant,project,checklist,revision),
  FOREIGN KEY(tenant,project,checklist) REFERENCES checklists(tenant,project,id)
);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, occurred_at TEXT NOT NULL, tenant TEXT NOT NULL,
  actor TEXT NOT NULL, role TEXT NOT NULL, project TEXT, action TEXT NOT NULL,
  target TEXT, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_scope ON audit(tenant,project,id);
"""


def utcnow():
    """无入参，返回带时区的 UTC 时间，时钟异常时向上抛出。"""
    return datetime.now(timezone.utc)


def encode(value):
    """入参为可序列化数据，返回紧凑 JSON，遇到未支持的类型时抛出。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def decode(value):
    """入参为持久化 JSON 字符串，返回解码对象，损坏时抛出。"""
    return json.loads(value)


class Problem(Exception):
    """可公开的固定业务错误，附带数据仅用于可见的人工提示。"""

    def __init__(self, code, msg, status=409, data=None):
        """入参为错误码、提示、HTTP 状态和可选数据，保存错误信息供接入层返回。"""
        super().__init__(msg)
        self.code, self.msg, self.status, self.data = code, msg, status, data


class Store:
    """本机数据库，每次访问独立连接。"""

    def __init__(self, filename):
        """入参为数据库路径，创建必要目录，初始化失败时阻止启动。"""
        self.filename = filename
        filename.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def tx(self, write=False):
        """入参为是否写入，提供一个连接，业务或审计失败时完整回滚并抛出。"""
        db = sqlite3.connect(self.filename, isolation_level=None, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")  # 在读当前状态前获取写锁，避免并发审批与覆盖。
            yield db
            if write:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()  # 审计失败走同一路径，确保结果和审计不可分割。
            raise
        finally:
            db.close()


def event(db, actor, action, *, tenant=None, project=None, target=None, detail=None):
    """入参为事务、身份、动作及隔离域，写入可追溯事件，任何写失败均向上抛出。"""
    db.execute(
        "INSERT INTO audit(occurred_at,tenant,actor,role,project,action,target,detail) VALUES(?,?,?,?,?,?,?,?)",
        (utcnow().isoformat(), tenant or actor.tenant, actor.id, actor.role, project, action, target,
         encode(detail or {})),
    )
