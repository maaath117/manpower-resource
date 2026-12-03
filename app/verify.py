"""可执行验收：隔离数据库的 50 单场景及可选的真实本机模型核验。"""

import argparse
import copy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from onboarding.audit import Store, decode, utcnow
from onboarding.cli import PROJECT, bootstrap
from onboarding.gateway import create_app
from onboarding.sample import build_sample
from onboarding.settings import ROOT, load_settings


def request(client, method, path, *, token=None, project=PROJECT, expected=200, code=None, **kwargs):
    """入参为客户端、身份与断言条件，返回统一响应数据，失败打印接口和合约错误。"""
    params = dict(kwargs.pop("params", {}))
    if project:
        params["projectId"] = project
    # 同时携带自定义头：云端发布平台的代理会用自己的 JWT 覆盖 Authorization。
    headers = {"Authorization": "Bearer " + token, "X-Onboarding-Token": token} if token else {}
    response = client.request(method, "/api/v1" + path, params=params, headers=headers, **kwargs)
    value = response.json()
    assert response.status_code == expected, (method, path, expected, response.status_code, value.get("error"))
    assert set(value) == {"ok", "data", "error"}
    assert value["ok"] is (expected < 400)
    if code:
        assert value["error"]["code"] == code, (path, value["error"])
    return value["data"]


def exercise(folder):
    """入参为隔离数据库目录，运行验收并返回结果，任一口径不符时抛出断言。"""
    settings = load_settings()
    settings["storage"]["database"] = folder / "test.sqlite3"
    settings["server"]["requests_per_minute"] = 3000
    settings["ollama"]["url"] = "http://127.0.0.1:1"  # 隔离测试不依赖任何上游服务。
    access_file = folder / "access.json"
    bootstrap(settings, access_file, False)
    admin = decode(access_file.read_text(encoding="utf-8"))["platform-admin"]["token"]
    db_store = Store(settings["storage"]["database"])
    sample = build_sample()
    today = sample["records"][0]["effectiveDate"]
    with TestClient(create_app(settings), base_url="http://127.0.0.1") as client:
        def call(method, path, **kwargs):
            """入参为相对 API 参数，绑定本测试客户端，断言失败时向上抛出。"""
            return request(client, method, path, **kwargs)

        def enroll(tenant, role):
            """入参为租户与业务角色，返回可用于认证的测试密钥。"""
            return call("POST", "/admin/users", token=admin, project=None,
                        json={"tenantId": tenant, "userId": role.lower(), "role": role})["token"]

        def review(token, current, node, decision="accepted", **kwargs):
            """入参为执行角色、清单与人工作业，提交测试动作并返回最新清单。"""
            return call("POST", "/review", token=token, json={"checklistId": current["id"],
                        "revision": current["revision"], "node": node, "decision": decision,
                        "reason": "合成验收脚本的受控决策", "recipient": "l2", "pending": "复核演练",
                        "dueAt": (utcnow() + timedelta(days=1)).isoformat()}, **kwargs)

        assert call("GET", "/health", project=None)["mode"] == "rule_only"
        for tenant in ("alpha", "beta"):
            call("POST", "/admin/tenants", token=admin, project=None, json={"id": tenant, "name": tenant})
            call("POST", "/admin/projects", token=admin, project=None,
                 json={"tenantId": tenant, "id": PROJECT, "name": tenant + " 项目"})
        call("POST", "/admin/projects", token=admin, project=None,
             json={"tenantId": "beta", "id": "beta-only", "name": "独立项目"})
        users = {number: enroll("alpha", f"L{number}") for number in range(1, 7)}
        outsider = enroll("beta", "L1")
        assert len(call("GET", "/projects", token=outsider)) == 2
        assert len(call("GET", "/projects", token=users[1])) == 1
        for denied in ("beta-only", "unknown"):
            call("GET", "/snapshot", token=users[1], project=denied, expected=403, code="FORBIDDEN")
        call("GET", "/snapshot", token=admin, expected=403, code="FORBIDDEN")
        call("GET", "/snapshot", token=users[6], expected=403, code="FORBIDDEN")
        call("GET", "/snapshot", expected=403, code="FORBIDDEN")
        call("POST", "/import", token=users[1], json=sample, expected=403, code="FORBIDDEN")

        imported = call("POST", "/import", token=users[3], json=sample)
        assert call("POST", "/import", token=users[3], json=sample)["replayed"]
        call("GET", "/snapshot", token=outsider, expected=404, code="NOT_FOUND")
        raw = call("GET", "/snapshot", token=users[3])
        assert raw["records"][46]["businessAt"] is None and raw["records"][46]["backfilledAt"]
        assert raw["receivedAt"] != raw["records"][0]["businessAt"]
        assert raw["records"][0]["source"]["location"] == "原表第 1 行"
        assert call("GET", "/external", token=users[6]) == []

        batch = call("POST", "/checklist", token=users[1], json={"rows": list(range(1, 51))})["results"]
        clean = [item for item in batch if item["status"] == "candidate" and len(item["missingItems"]) == 1]
        assert len(batch) == 50 and 45 <= len(clean) <= 50
        expected_materials = ["INFO-FORM", "SERVICE-ACK", "REGION-LIST"]
        for item in clean:
            missing = item["missingItems"][0]
            assert missing["itemId"] == expected_materials[(item["row"] - 1) % 3]
            assert missing["source"]["location"] and missing["source"]["itemNo"] == (item["row"] - 1) % 3 + 1
            assert item["itemReviewRecords"][0]["decisionRecord"] is None
        problems = {entry["code"] for item in batch for entry in item["openQuestions"]}
        assert {"DUPLICATE_RECORD", "MISSING_BUSINESS_TIME", "BROKEN_VERSION_CHAIN", "UNIT_MISMATCH",
                "UNLINKED_RECORD", "FIELD_MISSING", "FIELD_UNCONFIRMED"} <= problems
        assert batch[45]["fields"]["employeeCode"] == "missing" and batch[45]["fields"]["customerId"] == "unconfirmed"
        queue = call("GET", "/checklist", token=users[2], params={"queue": "true"})
        assert queue["total"] == 5
        review(users[2], batch[45], "formal", expected=409, code="RULE_FAILED")
        queued = review(users[1], batch[45], "queue", "unconfirmed")
        assert queued["status"] == "manual_queue" and queued["reviewHistory"][-1]["actor"] == "l1"
        review(users[1], clean[0], "formal", expected=403, code="FORBIDDEN")
        review(users[2], clean[0], "formal", expected=409, code="INVALID_STATE")
        review(users[5], clean[0], "external", expected=409, code="INVALID_STATE")

        rejected = 0
        for index, item in enumerate(clean):
            versioned = review(users[2], item, "version")
            if index == 0:
                review(users[2], item, "ownership", expected=409, code="INVALID_STATE")
            owned = review(users[2], versioned, "ownership")
            outcome = "rejected" if 1 <= index <= 5 else "accepted"
            reviewed = review(users[1], owned, "items", outcome)
            record = reviewed["itemReviewRecords"][0]["decisionRecord"]
            assert record["actor"] == "l1" and record["decision"] == outcome and record["ruleVersion"] == "SH-V1"
            if outcome == "rejected":
                rejected += 1
                assert reviewed["status"] == "manual_queue"
                review(users[2], reviewed, "formal", expected=409, code="INVALID_STATE")
            else:
                assert review(users[2], reviewed, "formal")["status"] == "formal_confirmed"
        assert rejected / len(clean) <= 0.2  # 驳回为脚本事先设定的合成输入，不估算现实驳回率。
        first = call("GET", "/checklist/" + clean[0]["id"], token=users[4])
        assert call("GET", "/external", token=users[6]) == []
        external = review(users[5], first, "external")
        assert external["status"] == "external_confirmed"
        visible = call("GET", "/external", token=users[6])
        assert len(visible) == 1 and visible[0]["id"] == first["id"] and "reviewHistory" not in visible[0]
        assert call("POST", "/checklist", token=users[1], json={"rows": [1]})["results"][0]["id"] == first["id"]
        call("GET", "/checklist/" + first["id"], token=outsider, expected=404, code="NOT_FOUND")
        call("GET", "/audit", token=users[3], expected=403, code="FORBIDDEN")
        logs = call("GET", "/audit", token=users[4])
        assert any(log["action"] == "review.external" and log["actor"] == "l5" and
                   log["detail"]["ruleVersion"] == "SH-V1" for log in logs)
        query = {"customerId": "DEMO-C1", "region": "CN-SH", "asOf": today}
        knowledge = call("GET", "/wiki", token=users[2], params=query)
        assert len(knowledge["pages"]) == 3 and sum(edge["kind"] == "CITES" for edge in knowledge["edges"]) == 3
        ask = {**query, "question": "服务确认回执需要几份？"}
        offline = call("POST", "/wiki/ask", token=users[2], json=ask)
        assert offline["code"] == "MODEL_UNAVAILABLE" and not offline["answer"] and offline["modelFailedAt"]
        with patch("onboarding.harness.Harness.select", return_value={"refs": [999]}):
            bad_model = call("POST", "/wiki/ask", token=users[2], json=ask)
            assert bad_model["mode"] == "no_source" and not bad_model["answer"] and bad_model["openQuestions"]
        with patch("onboarding.harness.Harness.select", return_value={"refs": [1]}):
            answer = call("POST", "/wiki/ask", token=users[2], json=ask)
            assert answer["answer"][0]["itemId"] == "SERVICE-ACK" and answer["answer"][0]["source"]["itemNo"] == 2

        changed = copy.deepcopy(sample)
        changed["sourceRevision"] = 2
        changed["records"][0]["materials"][0]["itemId"] = None
        changed["records"][0]["materials"][0]["name"] = "服务确认回执单"
        with db_store.tx(write=True) as db:
            db.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON audit WHEN NEW.action='snapshot.imported' "
                       "BEGIN SELECT RAISE(ABORT,'injected audit error'); END")
        call("POST", "/import", token=users[3], json=changed, expected=503, code="INVALID_STATE")
        assert call("GET", "/snapshot", token=users[3])["id"] == imported["snapshotId"]
        with db_store.tx(write=True) as db:
            db.execute("DROP TRIGGER fail_audit")
        second = call("POST", "/import", token=users[3], json=changed)
        assert second["snapshotId"] != imported["snapshotId"]
        stale = call("POST", "/checklist", token=users[1], json={"rows": [1], "snapshotId": imported["snapshotId"]})
        assert stale["snapshot"]["stale"]
        call("POST", "/import", token=users[3], json=sample, expected=409, code="SNAPSHOT_STALE")
        assert not call("GET", "/snapshot", token=users[3])["stale"]
        with patch("onboarding.harness.Harness.select", return_value={"matches": [{"task": 1, "ref": 1}]}):
            fallback = call("POST", "/checklist", token=users[1], json={"rows": [1]})["results"][0]
            assert fallback["mode"] == "rag" and fallback["modelCandidates"][0]["source"]["itemNo"] == 2
            assert fallback["status"] == "manual_queue" and fallback["missingItems"] == []
        invalid = {**changed, "employeeName": "不应进入数据存储的字段"}
        fail_state = call("POST", "/import", token=users[3], json=invalid, expected=422, code="INVALID_STATE")
        assert fail_state["snapshotId"] == second["snapshotId"] and fail_state["lastFailureAt"]
        call("GET", "/external", token=users[6], expected=409, code="SNAPSHOT_STALE")
        call("DELETE", "/admin/users/l1", token=admin, project=None, params={"tenantId": "alpha"})
        call("GET", "/me", token=users[1], expected=403, code="FORBIDDEN")
    return len(batch), len(clean), rejected


def live(base, credentials, require_model, sharecode=None):
    """入参为试点地址、凭据、是否要求模型与分享码，实际核验 HTTP 和 Ollama 引用，失败时抛出断言。"""
    keys = decode(credentials.read_text(encoding="utf-8"))
    # 云端发布链接需要 sharecode 才能通过入口校验；本机地址传空即可。
    extra = {"params": {"sharecode": sharecode}} if sharecode else {}
    with httpx.Client(base_url=base, timeout=80, trust_env=False, **extra) as client:
        assert "入职材料工作台" in client.get("/").text
        assert client.get("/assets/workbench.js").is_success and client.get("/assets/style.css").is_success
        health = request(client, "GET", "/health", project=None)
        assert health["status"] == "ready"
        snap = request(client, "GET", "/snapshot", token=keys["demo-l2"]["token"])
        assert snap["total"] == 50 and not snap["stale"]
        ask = {"customerId": "DEMO-C1", "region": "CN-SH", "asOf": snap["records"][0]["effectiveDate"],
               "question": "服务确认回执需要几份？只引用服务确认回执对应的规则片段。"}
        answer = request(client, "POST", "/wiki/ask", token=keys["demo-l2"]["token"], json=ask)
        cited = [(item["itemId"], item["source"]["itemNo"]) for item in answer["answer"]] == [("SERVICE-ACK", 2)]
        if require_model:
            assert health["modelAvailable"] and answer["mode"] == "rag" and cited, (health, answer)
        print(f"Live HTTP ready, Ollama={health['modelAvailable']}, mode={answer['mode']}, citation_verified={cited}")


def main():
    """无入参，执行本地验收脚本，可选在运行中的试点核验真实模型。"""
    parser = argparse.ArgumentParser(description="50 单回归与实际推理核验")
    parser.add_argument("--live", help="本机试点地址")
    parser.add_argument("--credentials", type=Path, default=ROOT / "data/private/pilot-access.json")
    parser.add_argument("--require-model", action="store_true")
    parser.add_argument("--sharecode", help="云端发布链接的分享码，仅 --live 指向公网地址时需要")
    args = parser.parse_args()
    if args.require_model and not args.live:
        parser.error("--require-model 需要 --live")
    with TemporaryDirectory(dir=ROOT / "data", prefix="verification-") as temp:
        total, verified, rejected = exercise(Path(temp))
    print(f"Synthetic acceptance: {verified}/{total} complete; {total - verified} manual; "
          f"{rejected}/{verified} preconfigured rejection decisions.")
    if args.live:
        live(args.live, args.credentials, args.require_model, args.sharecode)


if __name__ == "__main__":
    (ROOT / "data").mkdir(exist_ok=True)
    main()
