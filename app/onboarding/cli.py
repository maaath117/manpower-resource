"""本地部署、演示导出和管理员引导命令。"""

import argparse
import json
from pathlib import Path

import uvicorn

from .access import ADMIN, BOOTSTRAP, PLATFORM, Actor, issue_user
from .audit import Store, event
from .contracts import Export
from .gateway import create_app
from .intake import import_snapshot
from .sample import build_sample
from .settings import load_settings

TENANT = "pilot"
PROJECT = "dlg-fsg-onboarding"


def bootstrap(settings, filename, demo):
    """入参为配置、私有凭据文件及是否加演练数据，返回无内容，写入冲突时完整失败。"""
    store = Store(settings["storage"]["database"])
    if filename.exists():
        raise SystemExit("凭据文件已存在，保留既有账号")
    filename.parent.mkdir(parents=True, exist_ok=True)
    created_file = False
    try:
        with store.tx(write=True) as db:
            if db.execute("SELECT 1 FROM users WHERE role=?", (ADMIN,)).fetchone():
                raise SystemExit("已有管理员，请使用原凭据")
            db.execute("INSERT INTO tenants VALUES(?,?)", (PLATFORM, "平台"))
            admin = issue_user(db, BOOTSTRAP, PLATFORM, "platform-admin", ADMIN)
            credentials = {"platform-admin": {"role": ADMIN, "token": admin}}
            if demo:
                db.execute("INSERT INTO tenants VALUES(?,?)", (TENANT, "入职核对演练租户"))
                db.execute("INSERT INTO projects(tenant,id,name) VALUES(?,?,?)",
                           (TENANT, PROJECT, "跨区域员工入职材料协同"))
                event(db, BOOTSTRAP, "project.created", tenant=TENANT, project=PROJECT, target=PROJECT)
                for rank in range(1, 7):
                    role = f"L{rank}"
                    user = f"demo-{role.lower()}"
                    credentials[user] = {"role": role, "token": issue_user(db, BOOTSTRAP, TENANT, user, role)}
                project = db.execute("SELECT * FROM projects WHERE tenant=? AND id=?", (TENANT, PROJECT)).fetchone()
                import_snapshot(db, Actor(TENANT, "demo-l3", "L3"), project, Export.model_validate(build_sample()))
            # 用独占创建避免凭据误覆盖。文件与数据库均在本机，调用方限制目录权限。
            with filename.open("x", encoding="utf-8") as handle:
                created_file = True
                json.dump(credentials, handle, ensure_ascii=False, indent=2)
    except BaseException:
        if created_file:
            filename.unlink(missing_ok=True)
        raise
    print("初始账号已创建。请通过私有凭据文件读取账号密钥。")


def main():
    """无入参，从命令行选择启动、引导或生成样例，参数错误时退出。"""
    parser = argparse.ArgumentParser(description="入职材料工作台")
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="启动本机试点")
    init = commands.add_parser("bootstrap", help="初始化平台账号")
    init.add_argument("--credentials-file", type=Path, required=True)
    init.add_argument("--demo", action="store_true")
    example = commands.add_parser("example", help="生成可导入的合成演练 JSON")
    example.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "example":
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump(build_sample(), handle, ensure_ascii=False, indent=2)
        return
    settings = load_settings(args.config)
    if args.command == "bootstrap":
        bootstrap(settings, args.credentials_file, args.demo)
    else:
        uvicorn.run(create_app(settings), host=settings["server"]["host"], port=settings["server"]["port"],
                    access_log=False, proxy_headers=False, server_header=False)


if __name__ == "__main__":
    main()  # 作为 Python 模块运行时从命令行启动。
