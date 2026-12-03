"""L0 身份、角色与租户授权，管理权限与业务权限分别发放。"""

import hashlib
import secrets
from dataclasses import dataclass

from .audit import Problem, event

PLATFORM = "_saas"  # 保留身份空间，租户账号无法申领。
ADMIN = "SAAS_ADMIN"


@dataclass(frozen=True)
class Actor:
    """由服务端从密钥解析得到的不可变身份。"""

    tenant: str
    id: str
    role: str


ANONYMOUS = Actor(PLATFORM, "anonymous", "anonymous")
BOOTSTRAP = Actor(PLATFORM, "bootstrap", ADMIN)


def digest(token):
    """入参为随机密钥，返回摘要，非字符串输入时抛出。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def authenticate(db, authorization):
    """入参为数据库和 Authorization，返回活动账号身份，凭据无效时返回 None。"""
    scheme, _, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not token.isascii() or not 40 <= len(token) <= 100:
        return None
    row = db.execute("SELECT tenant,id,role FROM users WHERE digest=? AND active=1", (digest(token),)).fetchone()
    return Actor(**dict(row)) if row else None


def forbidden():
    """无入参，返回统一权限错误，不透露目标资源是否存在。"""
    return Problem("FORBIDDEN", "没有访问权限", 403)


def require(db, actor, *roles):
    """入参为事务、身份和允许角色，成功无返回，越权或凭据撤销时抛出。"""
    if actor.role not in roles:
        raise forbidden()
    # 对敏感操作再次核对活动状态，避免被撤销的会话提交后续写入。
    if not db.execute("SELECT 1 FROM users WHERE tenant=? AND id=? AND active=1",
                      (actor.tenant, actor.id)).fetchone():
        raise forbidden()


def project_scope(db, actor, project_id, *roles):
    """入参为身份、项目与角色，返回同租户项目行，权限或项目范围不符时抛出。"""
    require(db, actor, *roles)
    project = db.execute("SELECT * FROM projects WHERE tenant=? AND id=?", (actor.tenant, project_id)).fetchone()
    if project is None:
        raise forbidden()  # 跨租户与不存在项目使用同一响应。
    return project


def issue_user(db, actor, tenant, user_id, role):
    """入参为事务与目标账号，返回只展示一次的随机密钥，重复账号或租户错误时抛出。"""
    if not db.execute("SELECT 1 FROM tenants WHERE id=?", (tenant,)).fetchone():
        raise Problem("NOT_FOUND", "找不到租户", 404)
    if db.execute("SELECT 1 FROM users WHERE tenant=? AND id=?", (tenant, user_id)).fetchone():
        raise Problem("INVALID_STATE", "账号已存在")
    key = secrets.token_urlsafe(36)
    db.execute("INSERT INTO users(tenant,id,role,digest) VALUES(?,?,?,?)", (tenant, user_id, role, digest(key)))
    event(db, actor, "account.created", tenant=tenant, target=user_id, detail={"role": role})
    return key
