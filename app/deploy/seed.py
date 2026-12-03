"""云端沙箱初始化：保证固定演示账号在任意冷启动后都可用。

为什么需要这个文件：
  发布沙箱只上传源码，随包携带的 SQLite 二进制和 JSON 未必会被保留；冷启动后库里没有账号，
  所有 token 都会 403。这里在启动时检查 users 表：
    · 表为空 → 先 bootstrap --demo 建租户、项目与合成快照；
    · 随后把七个演示账号的密钥摘要对齐到 deploy/seed_accounts.py 中登记的值。
  这样试用者手里的 token 在每次冷启动后依然有效，且只影响预置的演示账号。

  仅用于公网演练实例：数据全部是合成样例，token 按角色分发，不含真实业务字段。

用法：由 deploy/online_entry.py 在 create_app 之前调用 ensure_seeded(settings)。
"""

import json
import tempfile
from pathlib import Path

from onboarding.access import ADMIN, PLATFORM, digest
from onboarding.audit import Store, event
from onboarding.cli import TENANT, bootstrap
from onboarding.access import BOOTSTRAP

try:  # 正常路径：随源码上传的 Python 常量，不受扩展名过滤影响。
    from seed_accounts import ACCOUNTS
except ImportError:  # 本地演练时允许退回 JSON 文件。
    _json = Path(__file__).with_name("seed-accounts.json")
    ACCOUNTS = json.loads(_json.read_text(encoding="utf-8")) if _json.exists() else {}


def ensure_seeded(settings):
    """入参为配置，返回是否写入过数据。

    表为空时执行 bootstrap；无论是否为空，都把预置账号的摘要对齐到种子值。
    失败时向上抛出，避免带着不可登录的空库对外提供服务。
    """
    if not ACCOUNTS:
        print("没有可用的账号种子，跳过初始化", flush=True)
        return False

    store = Store(settings["storage"]["database"])
    with store.tx() as db:
        existing = db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

    if not existing:
        with tempfile.TemporaryDirectory() as temp:
            # bootstrap 只接受不存在的文件，且会生成随机密钥；随后用种子值覆盖。
            bootstrap(settings, Path(temp) / "bootstrap-access.json", True)

    changed = 0
    with store.tx(write=True) as db:
        for user, info in ACCOUNTS.items():
            tenant = PLATFORM if info["role"] == ADMIN else TENANT
            row = db.execute("SELECT digest FROM users WHERE tenant=? AND id=?", (tenant, user)).fetchone()
            target = digest(info["token"])
            if row is None:
                db.execute("INSERT INTO users(tenant,id,role,digest) VALUES(?,?,?,?)",
                           (tenant, user, info["role"], target))
                event(db, BOOTSTRAP, "account.seeded", tenant=tenant, target=user, detail={"role": info["role"]})
                changed += 1
            elif row["digest"] != target:
                db.execute("UPDATE users SET digest=?, active=1 WHERE tenant=? AND id=?", (target, tenant, user))
                changed += 1
        total = db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]

    print(f"演示账号就绪：{total} 个账号，本次对齐 {changed} 个", flush=True)
    return True


def diag(settings, token=None):
    """入参为配置与可选待核对的密钥，返回数据库与种子的只读诊断信息。

    仅用于排障：不返回任何密钥明文，只回答该密钥能否匹配到账号。
    """
    path = settings["storage"]["database"]
    store = Store(path)
    with store.tx() as db:
        users = db.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"]
        names = [row["id"] for row in db.execute("SELECT id FROM users ORDER BY id")]
        snapshots = db.execute("SELECT COUNT(*) AS n FROM snapshots").fetchone()["n"]
        audits = db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
        matched = None
        if token:
            row = db.execute("SELECT tenant,id FROM users WHERE digest=? AND active=1", (digest(token),)).fetchone()
            matched = dict(row) if row else None
    return {"db": str(path), "exists": path.exists(), "users": users, "names": names,
            "snapshots": snapshots, "audit": audits, "seedAccounts": len(ACCOUNTS),
            "matched": matched}
