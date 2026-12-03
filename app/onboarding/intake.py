"""L1 从脱敏只读导出生成独立、可追溯的快照。"""

import hashlib
from datetime import datetime, timedelta
from uuid import uuid4

from .audit import Problem, decode, encode, event, utcnow


def get_snapshot(db, project, snapshot_id=None):
    """入参为事务、项目和可选快照编号，返回聚合快照，无可见记录时抛出。"""
    row = db.execute("SELECT * FROM snapshots WHERE tenant=? AND project=? AND id=?",
                     (project["tenant"], project["id"], snapshot_id or project["active_snapshot"])).fetchone()
    if row is None:
        raise Problem("NOT_FOUND", "当前项目没有该快照", 404)
    return {"id": row["id"], "receivedAt": row["received_at"], **decode(row["payload"])}


def freshness(project, snapshot, storage):
    """入参为项目、快照和寿命配置，返回当前状态及人工处理提示。"""
    last_failure = project["last_failure"]
    historical = snapshot["id"] != project["active_snapshot"]
    expired = utcnow() - datetime.fromisoformat(snapshot["exportedAt"]) > timedelta(
        hours=storage["max_snapshot_age_hours"])
    stale = historical or expired or bool(last_failure)
    return {"stale": stale, "historical": historical, "lastFailureAt": last_failure,
            "receivedAt": snapshot["receivedAt"], "exportedAt": snapshot["exportedAt"],
            "warning": "SNAPSHOT_STALE：请人工核验；保留上次快照" if stale else None}


def rule_key(rule):
    """入参为版本对象，返回客户、地区、版本三元组，字段缺失时抛出。"""
    return rule["customerId"], rule["region"], rule["version"]


def merge_rules(previous, incoming):
    """入参为既有与本次规则，返回有状态的版本历史，覆盖已确认原文或复活作废记录时拒绝。"""
    versions = {rule_key(rule): rule for rule in previous}
    seen = set()
    transitions = {"unconfirmed": {"unconfirmed", "confirmed", "void"},
                   "confirmed": {"confirmed", "void"}, "void": {"void"}}
    for rule in incoming:
        key = rule_key(rule)
        if key in seen:
            raise Problem("RULE_FAILED", "本批次同一口径的规则版本重复", 422)
        seen.add(key)
        original = versions.get(key)
        if original:
            immutable_fields = set(original) - {"state", "voidReason"}
            # 已登记的原文与有效期保持原貌，修订须创建新版本。
            if any(rule[field] != original[field] for field in immutable_fields) or (
                rule["state"] not in transitions[original["state"]]
            ) or (original["state"] == "void" and rule != original):
                raise Problem("INVALID_STATE", "规则历史冲突，请提供新版本或核实作废状态", 422)
        versions[key] = rule
    if len(versions) > 500:
        raise Problem("INVALID_STATE", "规则历史超出单项目试点容量", 422)
    return list(versions.values())


def import_snapshot(db, actor, project, body):
    """入参为项目及已校验导出，返回新快照编号，旧导出或冲突失败时保留当前快照。"""
    data = body.model_dump(mode="json")
    checksum = hashlib.sha256(encode(data).encode("utf-8")).hexdigest()
    current = get_snapshot(db, project) if project["active_snapshot"] else None
    received = utcnow()
    if current and body.sourceRevision == current["sourceRevision"] and checksum == current["sourceDigest"]:
        event(db, actor, "snapshot.replayed", project=project["id"], target=current["id"])
        return {"snapshotId": current["id"], "receivedAt": current["receivedAt"], "replayed": True}
    if current and (body.sourceRevision <= current["sourceRevision"]
                    or body.exportedAt < datetime.fromisoformat(current["exportedAt"])):
        raise Problem("SNAPSHOT_STALE", "导出序号或发生顺序落后，保留既有快照", 409)
    if body.exportedAt > received + timedelta(minutes=5):
        raise Problem("INVALID_STATE", "导出时间超出当前时钟容差", 422)
    data["rules"] = merge_rules(current["rules"] if current else [], data["rules"])
    data["sourceDigest"] = checksum
    snapshot_id = uuid4().hex
    db.execute("INSERT INTO snapshots VALUES(?,?,?,?,?,?)",
               (actor.tenant, project["id"], snapshot_id, body.sourceRevision, received.isoformat(), encode(data)))
    db.execute("UPDATE projects SET active_snapshot=?,last_failure=NULL WHERE tenant=? AND id=?",
               (snapshot_id, actor.tenant, project["id"]))
    event(db, actor, "snapshot.imported", project=project["id"], target=snapshot_id,
          detail={"sourceRevision": body.sourceRevision, "batchId": body.batchId, "recordCount": len(body.records),
                  "exportedAt": data["exportedAt"], "receivedAt": received.isoformat()})
    return {"snapshotId": snapshot_id, "receivedAt": received.isoformat(), "replayed": False}


def mark_import_failure(db, actor, project, code):
    """入参为已授权导入失败信息，保留活动快照并返回人工提示，审计失败时回滚。"""
    when = utcnow().isoformat()
    db.execute("UPDATE projects SET last_failure=? WHERE tenant=? AND id=?", (when, actor.tenant, project["id"]))
    detail = {"lastFailureAt": when, "snapshotId": project["active_snapshot"], "warning": "请人工核验上次快照"}
    event(db, actor, "snapshot.import_failed", project=project["id"], target=project["active_snapshot"],
          detail={**detail, "code": code})
    return detail
