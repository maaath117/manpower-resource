"""刷新公网演练快照：只追加新快照，不动账号、权限与既有审计记录。

为什么不能直接重跑 bootstrap：
  凭据文件已存在时 bootstrap 会主动退出，且它只负责首次建库。

为什么不能直接把 build_sample() 原样导入：
  1) build_sample 的 sourceRevision 恒为 1，小于当前值会被判 SNAPSHOT_STALE（409）；
  2) 规则的 effectiveFrom 取当天日期，隔天导入同一版本会被判「规则历史冲突」（422）。
  所以这里保留已登记规则原文，只递增批次序号并刷新导出时间。

用法（服务器上，用运行用户执行）：
  sudo -u onboarding ONBOARDING_CONFIG=/etc/onboarding/config.yaml \
    /opt/onboarding/venv/bin/python deploy/refresh-demo-snapshot.py --dry-run
  去掉 --dry-run 即正式写入，并产生一条 snapshot.imported 审计记录。
"""

import argparse
import sys
from pathlib import Path

# 脚本位于 deploy/ 子目录，需把应用根目录加入模块搜索路径，否则找不到 onboarding 包。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from onboarding.access import Actor
from onboarding.audit import Store, utcnow
from onboarding.contracts import Export
from onboarding.intake import get_snapshot, import_snapshot
from onboarding.sample import build_sample
from onboarding.settings import load_settings

TENANT = "pilot"
PROJECT = "dlg-fsg-onboarding"
ACTOR = Actor(TENANT, "demo-l3", "L3")  # 与 bootstrap 中导入样例的身份保持一致，审计可追溯。


def main():
    """无入参以外的命令行选项，返回退出码；失败时抛出并保留原快照。"""
    parser = argparse.ArgumentParser(description="刷新演练快照")
    parser.add_argument("--config", help="配置路径，默认取 ONBOARDING_CONFIG 或 app/config.yaml")
    parser.add_argument("--dry-run", action="store_true", help="只检查是否可导入，不写库")
    args = parser.parse_args()

    settings = load_settings(args.config)
    store = Store(settings["storage"]["database"])

    with store.tx(write=True) as db:
        project = db.execute("SELECT * FROM projects WHERE tenant=? AND id=?", (TENANT, PROJECT)).fetchone()
        if project is None:
            raise SystemExit("找不到演练项目，请先执行 bootstrap --demo")
        current = get_snapshot(db, project)

        payload = build_sample()
        # 沿用已登记规则：原文、有效期、确认状态一律不动，避免被判规则历史冲突。
        payload["rules"] = current["rules"]
        # 批次序号必须严格递增，否则 import_snapshot 直接拒绝。
        payload["sourceRevision"] = current["sourceRevision"] + 1
        # 过期判定看 exportedAt，刷新它的同时也在审计里留下新的接收时间。
        payload["exportedAt"] = utcnow().isoformat()

        body = Export.model_validate(payload)
        if args.dry_run:
            print(f"dry-run 通过：revision {current['sourceRevision']} -> {body.sourceRevision}，未写库")
            return

        result = import_snapshot(db, ACTOR, project, body)
        print(f"已刷新：snapshot={result['snapshotId']} revision={body.sourceRevision} "
              f"receivedAt={result['receivedAt']}")
        total = db.execute("SELECT COUNT(*) AS n FROM users WHERE active=1").fetchone()["n"]
        audit = db.execute("SELECT COUNT(*) AS n FROM audit").fetchone()["n"]
        print(f"账号保留 {total} 个，审计记录累计 {audit} 条")


if __name__ == "__main__":
    main()
