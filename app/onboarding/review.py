"""L5 清单、待人工队列和分节点确认，所有检查和复核可追溯。"""

from datetime import datetime, timedelta
from uuid import uuid4

from .access import project_scope
from .audit import Problem, decode, encode, event, utcnow
from .intake import freshness, get_snapshot
from .rules import check, record_index

GENERATE = ("L1", "L2", "L5")
READ = ("L1", "L2", "L4", "L5")
EXTERNAL = (*READ, "L6")
REVIEW_ROLES = {"version": ("L2",), "ownership": ("L2",), "items": ("L1", "L2"),
                "formal": ("L2",), "queue": ("L1", "L2"), "external": ("L5",)}


def present(db, actor, project, payload, current):
    """入参为清单和当前快照状态，返回复核历史及人工时限，历史缺失时不会视为通过。"""
    rows = db.execute(
        "SELECT payload FROM review_events WHERE tenant=? AND project=? AND checklist=? ORDER BY revision",
        (actor.tenant, project["id"], payload["id"]),
    )
    history = [decode(row["payload"]) for row in rows]
    deadlines = [datetime.fromisoformat(payload["reviewDueAt"])]
    if history:
        deadlines.append(datetime.fromisoformat(history[-1]["dueAt"]))
    overdue = "external" not in payload["acceptedNodes"] and utcnow() > min(deadlines)
    item_records = [{"itemId": item["itemId"], "decisionRecord": payload["latestNodes"].get("items")}
                    for item in payload["missingItems"]]
    return {**payload, "snapshot": current, "reviewHistory": history, "itemReviewRecords": item_records,
            "reviewOverdue": overdue, "reviewWarning": "复核已超时，请人工升级处理" if overdue else None}


def load_checklist(db, project, checklist_id):
    """入参为项目与清单编号，返回本项目清单，无匹配时抛出同域错误。"""
    row = db.execute("SELECT payload FROM checklists WHERE tenant=? AND project=? AND id=?",
                     (project["tenant"], project["id"], checklist_id)).fetchone()
    if not row:
        raise Problem("NOT_FOUND", "当前项目没有该清单", 404)
    return decode(row["payload"])


def generate(store, actor, project_id, body, storage, harness):
    """入参为批核请求及本地 Harness，返回含来源的复核清单；异常单进入人工队列。"""
    with store.tx() as db:
        project = project_scope(db, actor, project_id, *GENERATE)
        snapshot = get_snapshot(db, project, body.snapshotId)
        rows = list(dict.fromkeys(body.rows))
        if max(rows) > len(snapshot["records"]):
            raise Problem("NOT_FOUND", "快照中没有该导出行", 404)
        available = {entry["row_no"]: decode(entry["payload"]) for entry in db.execute(
            "SELECT row_no,payload FROM checklists WHERE tenant=? AND project=? AND snapshot=?",
            (actor.tenant, project_id, snapshot["id"]))}
    index = record_index(snapshot["records"])
    prepared = [check(snapshot, row, index) for row in rows if row not in available]
    for result, _, _ in prepared:
        result["mode"] = "rule_only"
    if body.useModel and not freshness(project, snapshot, storage)["stale"]:
        harness.enrich(prepared)  # 推理不占用 SQLite 写锁，持久化前重新检查当前快照。
    drafted = {result["row"]: result for result, _, _ in prepared}
    with store.tx(write=True) as db:
        project = project_scope(db, actor, project_id, *GENERATE)
        state = freshness(project, snapshot, storage)
        results = []
        for row in rows:
            existing = db.execute("SELECT payload FROM checklists WHERE tenant=? AND project=? AND snapshot=? AND row_no=?",
                                  (actor.tenant, project_id, snapshot["id"], row)).fetchone()
            if existing:
                payload = decode(existing["payload"])
                action = "checklist.viewed"
            else:
                payload = drafted[row]
                if state["stale"]:
                    # 历史或导入失败的数据只能供人工参考，不能生成新的可确认清单。
                    payload["openQuestions"].append({"code": "SNAPSHOT_STALE", "message": state["warning"],
                                                     "source": payload["source"]})
                    payload.update({"missingItems": [], "modelCandidates": [], "mode": "rule_only"})
                queue = bool(payload["openQuestions"])
                codes = {entry["code"] for entry in payload["openQuestions"]}
                queue_code = ("SNAPSHOT_STALE" if state["stale"] else "UNLINKED_RECORD"
                              if "UNLINKED_RECORD" in codes else "RULE_FAILED" if queue else None)
                now = utcnow()
                payload.update({"id": uuid4().hex, "snapshotId": snapshot["id"], "revision": 0,
                                "status": "manual_queue" if queue else "candidate", "queueCode": queue_code,
                                "acceptedNodes": [], "latestNodes": {}, "createdAt": now.isoformat(),
                                "reviewDueAt": (now + timedelta(hours=storage["review_hours"])).isoformat()})
                db.execute("INSERT INTO checklists VALUES(?,?,?,?,?,?)",
                           (actor.tenant, project_id, payload["id"], snapshot["id"], row, encode(payload)))
                action = "checklist.generated"
            event(db, actor, action, project=project_id, target=payload["id"],
                  detail={"snapshotId": snapshot["id"], "ruleVersion": payload["ruleVersion"], "row": row,
                          "status": payload["status"], "mode": payload["mode"], "snapshotState": state,
                          "modelError": payload.get("modelError"), "modelFailedAt": payload.get("modelFailedAt"),
                          "suggestions": payload["missingItems"], "modelCandidates": payload["modelCandidates"],
                          "openQuestions": payload["openQuestions"]})
            results.append(present(db, actor, project, payload, state))
        return {"snapshotId": snapshot["id"], "snapshot": state, "results": results}


def submit(db, actor, project, body, storage):
    """入参为同项目人工操作，返回更新后清单；角色、步骤或并发锁不符时拒绝。"""
    current = load_checklist(db, project, body.checklistId)
    snapshot = get_snapshot(db, project, current["snapshotId"])
    state = freshness(project, snapshot, storage)
    if current["revision"] != body.revision:
        raise Problem("INVALID_STATE", "清单已更新，请刷新后复核")
    if not db.execute("SELECT 1 FROM users WHERE tenant=? AND id=? AND active=1",
                      (actor.tenant, body.recipient)).fetchone():
        raise Problem("INVALID_STATE", "交接接收人须为本租户有效账号", 422)
    now = utcnow()
    if body.dueAt <= now:
        raise Problem("INVALID_STATE", "交接截止时间必须晚于当前时间", 422)
    node = body.node
    accepted = set(current["acceptedNodes"])
    if node == "queue":
        if not current["openQuestions"] and not state["stale"] and not any(
            item["decision"] != "accepted" for item in current["latestNodes"].values()
        ):
            raise Problem("INVALID_STATE", "该清单没有需要人工接管的事项")
    else:
        if current["openQuestions"] or state["stale"]:
            raise Problem("SNAPSHOT_STALE" if state["stale"] else "RULE_FAILED", "请先完成人工核查并导入已核实来源")
        if "external" in accepted or ("formal" in accepted and node != "external"):
            raise Problem("INVALID_STATE", "已确认的正式记录已锁定")
        prerequisites = {"items": {"version"}, "formal": {"version", "ownership", "items"},
                         "external": {"formal"}}.get(node, set())
        if not prerequisites.issubset(accepted):
            raise Problem("INVALID_STATE", "前置人工节点尚未确认")
    decision = {**body.model_dump(mode="json"), "revision": current["revision"] + 1, "actor": actor.id,
                "role": actor.role, "at": now.isoformat(), "ruleVersion": current["ruleVersion"]}
    if node != "queue":
        if body.decision == "accepted":
            accepted.add(node)
        else:
            accepted.discard(node)
            if node == "version":
                accepted.discard("items")  # 版本判定失效后，旧条目复核也需重新确认。
    current["acceptedNodes"] = sorted(accepted)
    current["revision"] = decision["revision"]
    current["latestNodes"][node] = decision
    current["status"] = ("external_confirmed" if "external" in accepted else
                         "formal_confirmed" if "formal" in accepted else
                         "manual_queue" if current["openQuestions"] or state["stale"] or any(
                            value["decision"] != "accepted" for key, value in current["latestNodes"].items()
                            if key not in accepted and key != "queue"
                         ) else "candidate")
    db.execute("INSERT INTO review_events VALUES(?,?,?,?,?,?)",
               (actor.tenant, project["id"], body.checklistId, decision["revision"], node, encode(decision)))
    db.execute("UPDATE checklists SET payload=? WHERE tenant=? AND project=? AND id=?",
               (encode(current), actor.tenant, project["id"], body.checklistId))
    event(db, actor, "review." + node, project=project["id"], target=body.checklistId,
          detail={**decision, "snapshotId": snapshot["id"]})
    return present(db, actor, project, current, state)


def external_view(db, project, snapshot, storage):
    """入参为项目与活动快照，返回已获对外确认的视图，过期时要求人工核查。"""
    if freshness(project, snapshot, storage)["stale"]:
        raise Problem("SNAPSHOT_STALE", "当前口径须由人工重新核实", data={"warning": "请人工核查"})
    results = []
    for row in db.execute("SELECT payload FROM checklists WHERE tenant=? AND project=? AND snapshot=? ORDER BY row_no",
                          (project["tenant"], project["id"], snapshot["id"])):
        payload = decode(row["payload"])
        if "external" in payload["acceptedNodes"]:
            results.append({"id": payload["id"], "recordId": payload["recordId"], "ruleVersion": payload["ruleVersion"],
                            "items": payload["missingItems"], "confirmedAt": payload["latestNodes"]["external"]["at"]})
    return results
