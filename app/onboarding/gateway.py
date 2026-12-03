"""L0 FastAPI 接入与统一响应，受控路由只能访问已授权租户。"""

import re
import sqlite3
from collections import defaultdict
from datetime import date
from time import monotonic
from typing import Annotated

from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import TypeAdapter, ValidationError
from starlette.exceptions import HTTPException

from .access import ADMIN, ANONYMOUS, PLATFORM, authenticate, forbidden, issue_user, project_scope, require
from .audit import Problem, Store, decode, event
from .contracts import AskRequest, ChecklistRequest, Code, CreateProject, CreateTenant, CreateUser, Export, ReviewRequest
from .harness import Harness, wiki
from .intake import freshness, get_snapshot, import_snapshot, mark_import_failure
from .review import EXTERNAL, READ, REVIEW_ROLES, external_view, generate, load_checklist, present, submit
from .settings import ROOT, load_settings

BASE = "/api/v1"
INTERNAL = ("L1", "L2", "L3", "L4", "L5")
WIKI = ("L2", "L3", "L4", "L5")
ProjectID = Annotated[Code, Query(alias="projectId")]
CODE = TypeAdapter(Code)


def envelope(data=None):
    """入参为响应内容，返回统一成功字典，序列化失败由接入层处理。"""
    return {"ok": True, "data": data, "error": None}


def failure(problem):
    """入参为已公开错误，返回统一 JSON 与 HTTP 状态，不暴露内部堆栈。"""
    return JSONResponse({"ok": False, "data": problem.data,
                         "error": {"code": problem.code, "msg": problem.msg}}, status_code=problem.status)


class Ingress:
    """限流、限制实际请求字节数，并添加浏览器安全响应头。"""

    def __init__(self, app, settings):
        """入参为 ASGI 服务和流控配置，初始化实例，缺配置时抛出。"""
        self.app, self.settings = app, settings
        self.minute = -1
        self.hits = defaultdict(int)

    async def __call__(self, scope, receive, send):
        """入参为 ASGI 三元组，传递合法请求，异常流量返回统一错误。"""
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request_headers = dict(scope.get("headers", ()))
        scheme = request_headers.get(b"x-forwarded-proto", b"").split(b",")[-1].strip().lower()
        forwarded = request_headers.get(b"forwarded", b"").split(b",")[-1]
        forwarded_proto = re.search(rb'(?:^|;)\s*proto\s*=\s*"?([a-z]+)"?\s*(?:;|$)', forwarded, re.I)
        encrypted = scheme == b"https" or (forwarded_proto and forwarded_proto[1].lower() == b"https")
        address = self.settings["host"]
        listener = f"[{address}]" if ":" in address else address
        local_host = f"{listener}:{self.settings['port']}".encode("ascii")
        public = self.settings.get("public_demo", False) and request_headers.get(b"host") != local_host

        async def headers(message):
            """入参为 ASGI 响应事件，添加限制头并传递，发送失败时向上抛出。"""
            if message["type"] == "http.response.start":
                message["headers"] = [
                    *message.get("headers", []), (b"cache-control", b"no-store"),
                    (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                    (b"content-security-policy", b"default-src 'self'; frame-ancestors 'none'; "
                     b"object-src 'none'; base-uri 'none'; form-action 'self'"),
                ]
                if public and encrypted:
                    message["headers"].append((b"strict-transport-security", b"max-age=86400"))
            await send(message)

        # 外部入口须经 HTTPS 浏览，回环地址保留给启动和运维检查。
        if public and not encrypted:
            return await failure(Problem("FORBIDDEN", "请使用 HTTPS 地址访问工作台", 403))(scope, receive, headers)
        if scope["path"].startswith(BASE):
            minute = int(monotonic() // 60)
            if minute != self.minute:
                self.hits.clear()
                self.minute = minute
            peer = (scope.get("client") or ("local", 0))[0]
            self.hits[peer] += 1
            if self.hits[peer] > self.settings["requests_per_minute"]:
                return await failure(Problem("RATE_LIMITED", "请求过多，请稍后再试", 429))(scope, receive, headers)
        if scope["method"] in {"POST", "PUT", "PATCH"}:
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                if len(body) + len(chunk) > self.settings["max_body_bytes"]:
                    return await failure(Problem("INVALID_STATE", "请求体超出限制", 413))(scope, receive, headers)
                body.extend(chunk)
                if not message.get("more_body"):
                    break

            consumed = False

            async def replay():
                """无入参，首次返回验证后的请求体，后续读取底层事件。"""
                nonlocal consumed
                if consumed:
                    return await receive()
                consumed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            return await self.app(scope, replay, headers)
        return await self.app(scope, receive, headers)


def create_app(config=None):
    """入参为可选配置，返回 FastAPI 服务，无效配置、数据库或目录不可用时拒绝启动。"""
    config = config or load_settings()
    storage = config["storage"]
    imports_allowed = not config["server"].get("public_demo", False)
    store = Store(storage["database"])
    harness = Harness(config["ollama"])
    app = FastAPI(title="入职材料工作台", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Ingress, settings=config["server"])

    def actor_for(request: Request):
        """入参为 HTTP 请求，返回服务端解析的身份，凭据无效时统一拒绝。"""
        # 云端发布平台的代理会用自身 JWT 占用 Authorization，此时前端改由自定义头携带工作台密钥。
        forwarded = request.headers.get("x-onboarding-token", "").strip()
        authorization = f"Bearer {forwarded}" if forwarded else request.headers.get("authorization", "")
        with store.tx() as db:
            actor = authenticate(db, authorization)
        if not actor:
            raise forbidden()
        request.state.actor = actor
        return actor

    def allow(*roles):
        """入参为允许角色，返回 FastAPI 鉴权依赖，角色不符时在读取资源前拒绝。"""
        def guard(actor=Depends(actor_for)):
            """入参为认证身份，返回通过检查的身份，权限不符则抛出。"""
            with store.tx() as db:
                require(db, actor, *roles)
            return actor
        return Depends(guard)

    @app.exception_handler(Problem)
    def handle_problem(request, error):
        """入参为业务异常，返回标准错误；授权失败仅审计固定原因，忽略输入内容。"""
        if error.code == "FORBIDDEN":
            try:
                with store.tx(write=True) as db:
                    event(db, getattr(request.state, "actor", ANONYMOUS), "access.denied",
                          detail={"method": request.method})
            except sqlite3.Error:
                return failure(Problem("INVALID_STATE", "审计不可用，操作未执行", 503))
        return failure(error)

    @app.exception_handler(RequestValidationError)
    def handle_validation(request, error):
        """入参为请求和验证错误，仅返回固定提示，导入失败时为已授权项目留痕。"""
        detail = None
        if request.url.path == BASE + "/import":
            try:
                # JSON 读失败可能先于依赖执行，须由服务端重新认证后才允许写失败标记。
                actor = getattr(request.state, "actor", None) or actor_for(request)
                if not imports_allowed:
                    raise forbidden()
                project_id = CODE.validate_python(request.query_params.get("projectId"))
                with store.tx(write=True) as db:
                    project = project_scope(db, actor, project_id, "L3")
                    detail = mark_import_failure(db, actor, project, "INVALID_STATE")
            except ValidationError:
                pass
            except Problem as error:
                return handle_problem(request, error)
            except sqlite3.Error:
                return failure(Problem("INVALID_STATE", "审计不可用，操作未执行", 503))
        return failure(Problem("INVALID_STATE", "请求格式无效，请核对字段与脱敏内容", 422, detail))

    @app.exception_handler(HTTPException)
    def handle_http(request, error):
        """入参为框架异常，返回统一错误，隐藏框架详细内容。"""
        return failure(Problem("NOT_FOUND" if error.status_code == 404 else "INVALID_STATE",
                               "请求入口不存在或方法无效", error.status_code))

    @app.exception_handler(sqlite3.Error)
    def handle_storage(request, error):
        """入参为 SQLite 错误，返回固定故障提示，事务已在存储层回滚。"""
        return failure(Problem("INVALID_STATE", "存储或审计暂不可用，请人工核查", 503))

    @app.exception_handler(Exception)
    def handle_internal(request, error):
        """入参为意外错误，返回固定故障提示，不向接口输出内部状态。"""
        return failure(Problem("INVALID_STATE", "服务异常，请人工核查", 500))

    @app.get("/", include_in_schema=False)
    def homepage():
        """无入参，返回本机试点工作台页面，静态文件不存在时返回服务错误。"""
        return FileResponse(ROOT / "web" / "index.html")

    @app.get("/assets/{asset}", include_in_schema=False)
    def assets(asset):
        """入参为静态文件名，只返回白名单资源，其余请求统一拒绝。"""
        if asset not in {"workbench.js", "style.css"}:
            raise Problem("NOT_FOUND", "找不到页面资源", 404)
        return FileResponse(ROOT / "web" / asset)

    @app.get(BASE + "/health")
    def health():
        """无入参，返回服务及已配置本机模型的状态，存储故障时返回不可用。"""
        with store.tx() as db:
            db.execute("SELECT count(*) FROM projects").fetchone()
        available = harness.ready()
        return envelope({"status": "ready", "modelAvailable": available,
                         "mode": "rag" if available else "rule_only",
                         "publicDemo": not imports_allowed})

    @app.get(BASE + "/me")
    def identity(actor=Depends(actor_for)):
        """入参为已认证身份，返回账号、租户和角色，审计失败则查询失败。"""
        with store.tx(write=True) as db:
            event(db, actor, "session.verified")
        return envelope({"userId": actor.id, "tenantId": actor.tenant, "role": actor.role,
                         "importsAllowed": imports_allowed})

    @app.get(BASE + "/admin/tenants")
    def tenants(actor=allow(ADMIN)):
        """入参为平台管理员，返回可管理租户，权限或审计失败时拒绝。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            items = [dict(row) for row in db.execute("SELECT id,name FROM tenants WHERE id<>? ORDER BY id", (PLATFORM,))]
            event(db, actor, "tenant.listed")
        return envelope(items)

    @app.post(BASE + "/admin/tenants")
    def add_tenant(body: CreateTenant, actor=allow(ADMIN)):
        """入参为新租户与管理身份，返回租户信息，重复与越权时抛出。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            if db.execute("SELECT 1 FROM tenants WHERE id=?", (body.id,)).fetchone():
                raise Problem("INVALID_STATE", "租户编号已经存在")
            db.execute("INSERT INTO tenants VALUES(?,?)", (body.id, body.name))
            event(db, actor, "tenant.created", tenant=body.id, target=body.id)
        return envelope(body.model_dump())

    @app.get(BASE + "/admin/users")
    def users(tenantId: Code, actor=allow(ADMIN)):
        """入参为租户与管理员身份，只返回账号摘要字段，权限或审计失败时拒绝。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            rows = db.execute("SELECT id,role,active FROM users WHERE tenant=? AND tenant<>? ORDER BY id",
                              (tenantId, PLATFORM))
            result = [dict(row) for row in rows]
            event(db, actor, "account.listed", tenant=tenantId)
        return envelope(result)

    @app.post(BASE + "/admin/users")
    def add_user(body: CreateUser, actor=allow(ADMIN)):
        """入参为租户成员身份与角色，返回一次性显示的密钥，不保存或审计原密钥。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            key = issue_user(db, actor, body.tenantId, body.userId, body.role)
        return envelope({**body.model_dump(), "token": key})

    @app.delete(BASE + "/admin/users/{user_id}")
    def revoke_user(user_id: Code, tenantId: Code, actor=allow(ADMIN)):
        """入参为租户账号，返回撤销结果，平台账号或未知账号不可通过业务接口操作。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            updated = db.execute("UPDATE users SET active=0 WHERE tenant=? AND id=? AND tenant<>? AND active=1",
                                 (tenantId, user_id, PLATFORM))
            if not updated.rowcount:
                raise Problem("NOT_FOUND", "找不到有效的租户账号", 404)
            event(db, actor, "account.revoked", tenant=tenantId, target=user_id)
        return envelope({"userId": user_id})

    @app.post(BASE + "/admin/projects")
    def add_project(body: CreateProject, actor=allow(ADMIN)):
        """入参为租户与项目定义，返回已创建项目，未知租户或重复项目时拒绝。"""
        with store.tx(write=True) as db:
            require(db, actor, ADMIN)
            if not db.execute("SELECT 1 FROM tenants WHERE id=?", (body.tenantId,)).fetchone():
                raise Problem("NOT_FOUND", "找不到租户", 404)
            if db.execute("SELECT 1 FROM projects WHERE tenant=? AND id=?", (body.tenantId, body.id)).fetchone():
                raise Problem("INVALID_STATE", "该租户已有此项目")
            db.execute("INSERT INTO projects(tenant,id,name) VALUES(?,?,?)", (body.tenantId, body.id, body.name))
            event(db, actor, "project.created", tenant=body.tenantId, project=body.id, target=body.id)
        return envelope(body.model_dump())

    @app.get(BASE + "/projects")
    def projects(actor=allow(*INTERNAL, "L6")):
        """入参为租户成员，返回所属租户项目，权限或审计失败时拒绝。"""
        with store.tx(write=True) as db:
            require(db, actor, *INTERNAL, "L6")
            result = [dict(row) for row in db.execute("SELECT id,name FROM projects WHERE tenant=? ORDER BY id",
                                                       (actor.tenant,))]
            event(db, actor, "project.listed")
        return envelope(result)

    @app.post(BASE + "/import")
    def import_export(project_id: ProjectID, body: Export, actor=allow("L3")):
        """入参为脱敏批次与项目，返回新快照，失败时保留旧快照和失败时间。"""
        if not imports_allowed:
            raise forbidden()  # 公网演练只用本地预置合成样例，防止上传真实业务导出。
        rejected = None
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, "L3")
            try:
                result = import_snapshot(db, actor, project, body)
            except Problem as error:
                rejected = error
                # 无效导出在审核当前快照的同一事务内记失败，避免并发新快照被误标。
                if error.code == "SNAPSHOT_STALE":
                    event(db, actor, "snapshot.stale_rejected", project=project_id,
                          target=project["active_snapshot"])
                else:
                    error.data = mark_import_failure(db, actor, project, error.code)
        if rejected:
            raise rejected
        return envelope(result)

    @app.get(BASE + "/snapshot")
    def snapshot_view(project_id: ProjectID, offset: Annotated[int, Query(ge=0, le=1000)] = 0,
                      actor=allow(*INTERNAL)):
        """入参为项目和导出页偏移，返回指定范围的脱敏原行与时效标记，越权或空快照时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *INTERNAL)
            snapshot = get_snapshot(db, project)
            event(db, actor, "snapshot.viewed", project=project_id, target=snapshot["id"], detail={"offset": offset})
        return envelope({"id": snapshot["id"], "batchId": snapshot["batchId"], "sourceRevision": snapshot["sourceRevision"],
                         **freshness(project, snapshot, storage), "total": len(snapshot["records"]),
                         "records": [{"row": row, **record} for row, record in
                                     enumerate(snapshot["records"][offset:offset + 50], offset + 1)]})

    @app.get(BASE + "/rules")
    def rule_history(project_id: ProjectID, customerId: Code, region: Code, actor=allow(*WIKI)):
        """入参为客户和地区，返回项目内历史版本（含作废原因），权限或存储失败时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *WIKI)
            snapshot = get_snapshot(db, project)
            rows = [item for item in snapshot["rules"] if (item["customerId"], item["region"]) == (customerId, region)]
            event(db, actor, "rules.viewed", project=project_id, target=snapshot["id"],
                  detail={"versions": [item["version"] for item in rows]})
        return envelope(rows)

    @app.post(BASE + "/checklist")
    def checklist(project_id: ProjectID, body: ChecklistRequest, actor=allow("L1", "L2", "L5")):
        """入参为项目、快照和导出行，返回候选清单及人工提示，越权或持久化失败时拒绝。"""
        return envelope(generate(store, actor, project_id, body, storage, harness))

    @app.get(BASE + "/checklist")
    def checked(project_id: ProjectID, offset: Annotated[int, Query(ge=0, le=1000)] = 0, queue: bool = False,
                actor=allow(*READ)):
        """入参为项目与分页选项，返回活动快照的清单摘要或待人工队列，越权时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *READ)
            snapshot = get_snapshot(db, project)
            state = freshness(project, snapshot, storage)
            results = []
            for row in db.execute("SELECT payload FROM checklists WHERE tenant=? AND project=? AND snapshot=? ORDER BY row_no",
                                  (actor.tenant, project_id, snapshot["id"])):
                item = decode(row["payload"])
                if queue and not state["stale"] and item["status"] != "manual_queue" and not (
                    item["latestNodes"].get("external", {}).get("decision") in {"rejected", "unconfirmed"}
                ):
                    continue
                results.append({key: item[key] for key in ("id", "row", "status", "recordId", "ruleVersion", "reviewDueAt")})
            event(db, actor, "queue.viewed" if queue else "checklist.listed", project=project_id, target=snapshot["id"])
        return envelope({"snapshot": state, "total": len(results), "results": results[offset:offset + 50]})

    @app.get(BASE + "/checklist/{checklist_id}")
    def checked_detail(project_id: ProjectID, checklist_id: Code, actor=allow(*READ)):
        """入参为项目与清单，返回含来源和人工确认史的视图，越权时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *READ)
            data = load_checklist(db, project, checklist_id)
            snapshot = get_snapshot(db, project, data["snapshotId"])
            result = present(db, actor, project, data, freshness(project, snapshot, storage))
            event(db, actor, "checklist.viewed", project=project_id, target=checklist_id,
                  detail={"snapshotId": data["snapshotId"], "ruleVersion": data["ruleVersion"]})
        return envelope(result)

    @app.post(BASE + "/review")
    def review(project_id: ProjectID, body: ReviewRequest, actor=allow("L1", "L2", "L5")):
        """入参为角色绑定的复核请求，返回最新清单，前置步骤未通过或并发修改时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *REVIEW_ROLES[body.node])
            result = submit(db, actor, project, body, storage)
        return envelope(result)

    @app.get(BASE + "/external")
    def external(project_id: ProjectID, actor=allow(*EXTERNAL)):
        """入参为项目与角色，返回获人工确认的对外视图，快照过期或越权时拒绝。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *EXTERNAL)
            snapshot = get_snapshot(db, project)
            result = external_view(db, project, snapshot, storage)
            event(db, actor, "external.viewed", project=project_id, target=snapshot["id"],
                  detail={"visibleCount": len(result)})
        return envelope(result)

    @app.get(BASE + "/wiki")
    def knowledge(project_id: ProjectID, customerId: Code, region: Code, asOf: date, actor=allow(*WIKI)):
        """入参为受控项目和业务口径，返回 Wiki 与图谱，无法唯一定位时给出人工提示。"""
        with store.tx(write=True) as db:
            project = project_scope(db, actor, project_id, *WIKI)
            snapshot = get_snapshot(db, project)
            page = wiki(snapshot, customerId, region, asOf.isoformat())
            event(db, actor, "wiki.viewed", project=project_id, target=snapshot["id"],
                  detail={"ruleVersion": page["version"]})
        return envelope({**page, "snapshot": freshness(project, snapshot, storage)})

    @app.post(BASE + "/wiki/ask")
    def ask(project_id: ProjectID, body: AskRequest, actor=allow(*WIKI)):
        """入参为 Wiki 问题与口径，返回可核验原文，快照不可用只返回人工提示。"""
        with store.tx() as db:
            project = project_scope(db, actor, project_id, *WIKI)
            snapshot = get_snapshot(db, project)
            page = wiki(snapshot, body.customerId, body.region, body.asOf.isoformat())
            state = freshness(project, snapshot, storage)
        result = {"mode": "no_source", "answer": [], "openQuestions": [state["warning"]]} if state["stale"] else (
            harness.answer(page, body.question))
        with store.tx(write=True) as db:
            current = project_scope(db, actor, project_id, *WIKI)
            state = freshness(current, snapshot, storage)
            if state["stale"]:
                result = {"mode": "no_source", "answer": [], "openQuestions": [state["warning"]]}
            # 保留模型引用与运行结果，问题原文无需进入日志或知识库。
            event(db, actor, "wiki.asked", project=project_id, target=snapshot["id"],
                  detail={"ruleVersion": page["version"], "mode": result["mode"], "code": result.get("code"),
                          "modelFailedAt": result.get("modelFailedAt"),
                          "citations": [item["source"] for item in result["answer"]]})
        return envelope({**result, "snapshot": state, "version": page["version"]})

    @app.get(BASE + "/audit")
    def audit(project_id: ProjectID, before: Annotated[int | None, Query(ge=1)] = None, actor=allow("L4")):
        """入参为项目与游标，返回本项目审计事件，权限或审计失败时拒绝。"""
        with store.tx(write=True) as db:
            project_scope(db, actor, project_id, "L4")
            where = " AND id<?" if before is not None else ""
            params = (actor.tenant, project_id) if before is None else (actor.tenant, project_id, before)
            rows = db.execute("SELECT * FROM audit WHERE tenant=? AND project=?" + where + " ORDER BY id DESC LIMIT 100", params)
            records = [{**dict(row), "detail": decode(row["detail"])} for row in rows]
            event(db, actor, "audit.viewed", project=project_id, detail={"before": before})
        return envelope(records)

    return app
