/* 工作台只使用同源 API，外部文本始终以纯文本插入页面。 */
"use strict";

const byId = (id) => document.getElementById(id);
const roleNames = {SAAS_ADMIN: "SaaS 管理员", L1: "L1 一线服务专员", L2: "L2 流程协调", L3: "L3 台账与集成",
  L4: "L4 质量与权限", L5: "L5 业务负责人", L6: "L6 客户协同"};
const nodeNames = {version: "版本有效性", ownership: "责任归属", items: "逐项缺件复核", formal: "正式结论",
  queue: "转人工接管", external: "对外口径确认"};
const fieldNames = {employeeCode: "员工演练编号", customerId: "客户编号", region: "服务地区",
  effectiveDate: "生效日期", ruleVersion: "规则版本"};
const states = {confirmed: "已确认", missing: "缺失", unconfirmed: "未确认", candidate: "待复核",
  manual_queue: "待人工处理", formal_confirmed: "正式结论已确认", external_confirmed: "对外口径已确认",
  accepted: "确认", rejected: "驳回"};
const permissions = {snapshot: ["L1", "L2", "L3", "L4", "L5"], checks: ["L1", "L2", "L4", "L5"],
  import: ["L3"], wiki: ["L2", "L3", "L4", "L5"], external: ["L1", "L2", "L4", "L5", "L6"],
  audit: ["L4"], admin: ["SAAS_ADMIN"]};
const tabs = {snapshot: "原始快照", checks: "缺项清单与复核", import: "导入快照", wiki: "知识 Wiki",
  external: "对外口径", audit: "审计记录", admin: "租户管理"};
let token = sessionStorage.getItem("onboarding-token") || "";
let identity = null;
let projects = [];
let activeTab = "";
let routeRevision = 0;

/** 根据标签、白名单属性和纯文本子节点创建 DOM 节点。 */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) {
    if (name === "class") node.className = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (value !== null && value !== undefined && value !== false) node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(child);
  }
  return node;
}

/** 向业务 API 发起同源请求，返回数据或抛出固定错误。 */
async function api(path, {method = "GET", body, query = {}, scoped = true} = {}) {
  const params = new URLSearchParams(query);
  if (scoped && byId("project").value) params.set("projectId", byId("project").value);
  const suffix = params.size ? "?" + params.toString() : "";
  const headers = token ? {Authorization: "Bearer " + token, "X-Onboarding-Token": token} : {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/v1" + path + suffix, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body), redirect: "error",
  });
  const payload = await response.json();
  if (!payload.ok) {
    const error = new Error(payload.error.msg);
    error.code = payload.error.code;
    error.data = payload.data;
    throw error;
  }
  return payload.data;
}

/** 更新时间状态横幅，清空文本时收起。 */
function notice(text, style = "", target = byId("notice")) {
  target.hidden = !text;
  target.className = "notice " + style;
  target.textContent = text || "";
}

/** 在登录与工作台之间切换并刷新健康状态。 */
async function showHealth() {
  const slot = byId("health");
  try {
    const state = await api("/health", {scoped: false});
    slot.dataset.ready = String(state.modelAvailable);
    slot.lastElementChild.textContent = state.modelAvailable ? "本地模型可用" : "规则模式";
    if (state.publicDemo) byId("deployment").textContent = "线上演练 · 请仅输入合成演练内容";
  } catch {
    slot.dataset.ready = "false";
    slot.lastElementChild.textContent = "服务暂不可用";
  }
}

/** 取租户身份和项目，按服务端角色显示相应入口。 */
async function signIn() {
  const found = await api("/me", {scoped: false});
  projects = found.role === "SAAS_ADMIN" ? [] : await api("/projects", {scoped: false});
  identity = found;
  sessionStorage.setItem("onboarding-token", token);
  byId("login").hidden = true;
  byId("desk").hidden = false;
  byId("logout").hidden = false;
  byId("role").textContent = roleNames[identity.role];
  byId("account").textContent = found.userId + " · " + found.tenantId;
  byId("project-field").hidden = found.role === "SAAS_ADMIN";
  byId("project").replaceChildren(...projects.map((project) => el("option", {value: project.id}, project.name)));
  const visibleTabs = Object.keys(tabs).filter((key) =>
    permissions[key].includes(found.role) && (key !== "import" || found.importsAllowed !== false));
  byId("nav").replaceChildren(...visibleTabs.map((key) =>
    el("button", {type: "button", "data-tab": key, onclick: () => route(key)}, tabs[key])));
  await route(visibleTabs[0]);
}

/** 清空会话密钥、账号资料和上一角色的业务界面。 */
function signOut() {
  routeRevision += 1;
  token = "";
  identity = null;
  projects = [];
  sessionStorage.removeItem("onboarding-token");
  byId("token").value = "";
  byId("view").replaceChildren();
  byId("project").replaceChildren();
  byId("nav").replaceChildren();
  byId("desk").hidden = true;
  byId("logout").hidden = true;
  byId("login").hidden = false;
}

/** 切换导航，在异步切换中丢弃上一页面结果。 */
async function route(key, detail) {
  const current = ++routeRevision;
  activeTab = key;
  notice("");
  const view = byId("view");
  view.replaceChildren(el("p", {class: "muted"}, "正在加载…"));
  byId("title").textContent = tabs[key];
  byId("scope").textContent = projects.find((project) => project.id === byId("project").value)?.name || "项目配置";
  for (const button of byId("nav").children) {
    if (button.dataset.tab === key) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (!byId("project").value && key !== "admin") {
    view.replaceChildren(panel("本租户暂无项目", el("p", {class: "muted"}, "创建项目后即可开始使用。")));
    return;
  }
  try {
    const rendered = await views[key](detail);
    if (current === routeRevision) view.replaceChildren(...[rendered].flat());
  } catch (error) {
    if (current === routeRevision) {
      view.replaceChildren();
      notice(error.message, error.code === "NOT_FOUND" ? "warn" : "danger");
    }
  }
}

/** 生成有标题的业务区块。 */
function panel(title, ...children) {
  return el("section", {class: "panel"}, el("h2", {}, title), ...children);
}

/** 以原始材料名称、位置和项次表示来源。 */
function cite(source) {
  return source ? el("span", {class: "cite"}, source.document + " · " + source.location + " · 第 " + source.itemNo + " 项") : "待定位";
}

/** 按客户端时区显示 ISO 时间。 */
function timestamp(value) {
  return value ? new Date(value).toLocaleString("zh-CN", {hour12: false}) : "—";
}

/** 生成可横向滚动的数据表。 */
function table(headers, rows) {
  if (!rows.length) return el("p", {class: "muted"}, "暂无记录");
  return el("div", {class: "table-wrap"}, el("table", {},
    el("thead", {}, el("tr", {}, headers.map((name) => el("th", {scope: "col"}, name)))),
    el("tbody", {}, rows.map((row) => el("tr", {}, row.map((cell) => el("td", {}, cell ?? "—")))))));
}

/** 生成标签和关联输入框。 */
function field(label, name, options = {}) {
  return el("label", {}, label, el("input", {name, required: true, ...options}));
}

/** 用定义列表生成下拉选项。 */
function select(label, name, choices) {
  return el("label", {}, label, el("select", {name, required: true},
    choices.map(([value, text]) => el("option", {value}, text))));
}

/** 构建异步提交表单，提交期间禁用按钮，失败显示在本表单。 */
function form(buttonText, children, onSubmit) {
  const action = el("button", {type: "submit"}, buttonText);
  const message = el("div", {class: "notice", role: "status", hidden: true});
  return el("form", {class: "compact", onsubmit: async (event) => {
    event.preventDefault();
    action.disabled = true;
    notice("", "", message);
    try {
      await onSubmit(new FormData(event.currentTarget), message);
    } catch (error) {
      notice(error.message, "danger", message);
    } finally {
      action.disabled = false;
    }
  }}, ...children, el("div", {class: "row"}, action), message);
}

/** 提供分页入口。 */
function pagination(offset, total, onPage) {
  return el("div", {class: "actions noprint"},
    el("button", {class: "secondary", disabled: offset === 0, onclick: () => onPage(Math.max(0, offset - 50))}, "上一页"),
    el("span", {class: "meta"}, "共 " + total + " 条"),
    el("button", {class: "secondary", disabled: offset + 50 >= total, onclick: () => onPage(offset + 50)}, "下一页"));
}

/** 显示快照来源时间、校验状态和人工提示。 */
function snapshotStatus(snap) {
  return el("div", {class: "notice " + (snap.stale ? "warn" : "")},
    el("div", {}, "导出 " + timestamp(snap.exportedAt) + " · 接收 " + timestamp(snap.receivedAt)),
    snap.warning ? el("div", {}, snap.warning + (snap.lastFailureAt ? " · 失败 " + timestamp(snap.lastFailureAt) : "")) : null);
}

/** 展示租户原始导出页，包含业务发生时间和工单原文位置。 */
async function snapshotView(offset = 0) {
  const snap = await api("/snapshot", {query: {offset}});
  return panel("批次 " + snap.batchId, snapshotStatus(snap),
    table(["原行", "服务单", "关联编号", "业务发生", "回填时间", "来源"],
      snap.records.map((item) => [String(item.row), item.recordId, item.linkId, timestamp(item.businessAt),
        timestamp(item.backfilledAt), cite(item.source)])),
    pagination(offset, snap.total, (next) => route("snapshot", next)));
}

/** 展示脱敏导入入口，仅传用户确认的 JSON。 */
function importView() {
  return panel("导入脱敏只读导出", form("生成快照", [
    field("JSON 文件", "file", {type: "file", accept: ".json,application/json"}),
    el("label", {class: "inline"}, el("input", {type: "checkbox", name: "consent", required: true}),
      "我已检查源文件并确认其中只含脱敏业务字段"),
  ], async (values, message) => {
    const file = values.get("file");
    if (!file.size || file.size > 8 * 1024 * 1024) throw new Error("请选择 8 MB 以内的 JSON 文件");
    let data;
    try { data = JSON.parse(await file.text()); } catch { throw new Error("文件不能解析为 JSON"); }
    const result = await api("/import", {method: "POST", body: data});
    notice((result.replayed ? "快照已经存在" : "快照已导入") + " · " + timestamp(result.receivedAt), "", message);
  }));
}

/** 展示清单批量生成与现有复核队列。 */
async function checklistView(detail = {}) {
  if (detail.id) return checklistDetail(await api("/checklist/" + encodeURIComponent(detail.id)));
  const offset = detail.offset || 0;
  const queue = detail.queue || false;
  const list = await api("/checklist", {query: {offset, queue}});
  const canGenerate = ["L1", "L2", "L5"].includes(identity.role);
  const generated = el("div", {class: "stack"});
  const create = canGenerate ? panel("核对导出行", form("生成缺项清单", [
    field("原始行号", "rows", {value: "1", placeholder: "1 或 1-50 或 3,7"}),
    el("label", {class: "inline"}, el("input", {type: "checkbox", name: "useModel", checked: true}), "为未识别材料检索模型候选"),
  ], async (values) => {
    const rows = parseRows(values.get("rows"));
    const batch = await api("/checklist", {method: "POST", body: {rows, useModel: values.has("useModel")}});
    generated.replaceChildren(panel("本次核对结果", snapshotStatus(batch.snapshot),
      summaryTable(batch.results)));
  }), generated) : null;
  return [create, panel(queue ? "待人工队列" : "当前快照清单",
    el("div", {class: "actions noprint"},
      el("button", {class: "secondary", onclick: () => route("checks", {queue: !queue})}, queue ? "查看全部" : "只看待人工"),
      el("button", {class: "secondary", onclick: () => route("checks", {queue, offset})}, "刷新")),
    summaryTable(list.results), pagination(offset, list.total, (next) => route("checks", {queue, offset: next})))].filter(Boolean);
}

/** 解析人可读单行与区间，限制在单批 50 行。 */
function parseRows(value) {
  const rows = new Set();
  for (const part of value.trim().split(/[,，\s]+/)) {
    const match = /^(\d+)(?:-(\d+))?$/.exec(part);
    if (!match) throw new Error("行号格式示例为 1、1-50 或 3,7");
    const first = Number(match[1]);
    const last = Number(match[2] || match[1]);
    if (first < 1 || last > 1000 || last < first || last - first >= 50) throw new Error("范围须在 1 到 1000，单次最多 50 行");
    for (let number = first; number <= last; number += 1) rows.add(number);
  }
  if (rows.size > 50) throw new Error("单次最多核对 50 行");
  return Array.from(rows);
}

/** 使用一致的状态与详情入口展示清单摘要。 */
function summaryTable(items) {
  return table(["原行", "服务单", "规则版本", "状态", "查看"],
    items.map((item) => [String(item.row), item.recordId, item.ruleVersion,
      el("span", {class: "pill " + (item.status === "manual_queue" ? "warn" : "")}, states[item.status]),
      el("button", {class: "secondary", onclick: () => route("checks", {id: item.id})}, "详情")]));
}

/** 渲染可打印的缺项清单与关联复核记录。 */
function checklistDetail(item) {
  const reviewEntries = new Map(item.itemReviewRecords.map((entry) => [entry.itemId, entry.decisionRecord]));
  const rowActions = el("div", {class: "row noprint"},
    el("button", {class: "secondary", onclick: () => route("checks")}, "返回清单"),
    el("button", {class: "secondary", onclick: () => window.print()}, "打印"));
  const details = panel("服务单 " + item.recordId, el("div", {class: "spread result-head"}, cite(item.source), rowActions),
    snapshotStatus(item.snapshot), el("p", {class: "status-row"}, states[item.status] + " · 规则 " + (item.ruleVersion || "待确认")),
    ...(item.reviewWarning ? [el("div", {class: "notice warn"}, item.reviewWarning)] : []),
    ...(item.modelError ? [el("div", {class: "notice warn"}, "模型暂不可用 · " + timestamp(item.modelFailedAt) + " · 请人工核查")] : []),
    table(["缺项", "材料来源", "人工复核记录"], item.missingItems.map((entry) => {
      const record = reviewEntries.get(entry.itemId);
      return [entry.name, cite(entry.source), record ? record.actor + " · " + states[record.decision] + " · " +
        timestamp(record.at) : "待人工复核"];
    })),
    el("details", {class: "noprint"}, el("summary", {}, "五字段状态"),
      table(["字段", "状态"], Object.entries(item.fields).map(([field, state]) => [fieldNames[field], states[state]]))));
  const issues = item.openQuestions.length ? panel("人工核查事项", table(["事项", "原始位置"],
    item.openQuestions.map((issue) => [issue.message + (issue.field ? " · " + fieldNames[issue.field] : ""), cite(issue.source)]))) : null;
  const model = item.modelCandidates.length ? panel("模型匹配候选", table(["导出材料", "候选规则项", "引用"],
    item.modelCandidates.map((entry) => [entry.inputName, entry.suggestedName, cite(entry.source)]))) : null;
  const actions = reviewForm(item);
  const history = panel("人工复核记录", table(["节点", "决策", "经手", "交接", "时间"],
    item.reviewHistory.map((record) => [nodeNames[record.node], states[record.decision], record.actor,
      record.recipient + " · " + record.pending + " · 截止 " + timestamp(record.dueAt) + " · " + record.reason,
      timestamp(record.at)])));
  history.classList.add("noprint");
  return [details, issues, model, actions, history].filter(Boolean);
}

/** 根据当前角色与前置状态生成可用的人工节点表单。 */
function reviewForm(item) {
  const all = {L1: ["items", "queue"], L2: ["version", "ownership", "items", "formal", "queue"], L5: ["external"]};
  const accepted = item.acceptedNodes;
  const nodes = (all[identity.role] || []).filter((node) => {
    if (node === "queue") return item.status === "manual_queue" || item.snapshot.stale;
    if (item.openQuestions.length || item.snapshot.stale || accepted.includes("external")) return false;
    if (node === "external") return accepted.includes("formal");
    if (accepted.includes("formal")) return false;
    if (node === "items") return accepted.includes("version");
    if (node === "formal") return ["version", "ownership", "items"].every((prior) => accepted.includes(prior));
    return true;
  });
  if (!nodes.length) return null;
  const nextDay = new Date(Date.now() + 86400000);
  const localDue = new Date(nextDay.getTime() - nextDay.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
  const section = panel("提交人工复核", form("记录复核", [
    el("div", {class: "grid"}, select("人工节点", "node", nodes.map((node) => [node, nodeNames[node]])),
      select("复核结果", "decision", [["", "请选择"], ["accepted", "确认"], ["rejected", "驳回"], ["unconfirmed", "待核实"]])),
    el("div", {class: "grid"}, field("交接接收人账号", "recipient", {value: identity.userId}),
      field("交接截止时间", "dueAt", {type: "datetime-local", value: localDue})),
    field("待处理事项", "pending", {maxlength: 400}), field("复核依据", "reason", {maxlength: 400}),
  ], async (values) => {
    const valuesObject = Object.fromEntries(values);
    valuesObject.dueAt = new Date(valuesObject.dueAt).toISOString();
    await api("/review", {method: "POST", body: {...valuesObject, checklistId: item.id, revision: item.revision}});
    await route("checks", {id: item.id});
  }));
  section.classList.add("noprint");
  return section;
}

/** 展示外部视图，内容仅包括获人工确认结果。 */
async function externalView() {
  const items = await api("/external");
  return panel("已确认的对外口径", table(["服务单", "版本", "缺项及出处", "确认时间"], items.map((item) =>
    [item.recordId, item.ruleVersion, item.items.length
      ? el("ul", {class: "state-list"}, item.items.map((entry) => el("li", {}, entry.name + " · ", cite(entry.source))))
      : "清单无缺项", timestamp(item.confirmedAt)])));
}

/** 展示项目审计与既有详情，提供向前翻页。 */
async function auditView(before) {
  const logs = await api("/audit", {query: before ? {before} : {}});
  return panel("项目审计", table(["时间", "操作者", "动作", "追溯"], logs.map((entry) =>
    [timestamp(entry.occurred_at), entry.actor + " · " + entry.role, entry.action, el("details", {},
      el("summary", {}, entry.target || "查看详情"), el("pre", {}, JSON.stringify(entry.detail, null, 2)))])),
    el("div", {class: "actions"},
      el("button", {class: "secondary", onclick: () => route("audit")}, "查看最新"),
      el("button", {class: "secondary", disabled: logs.length < 100, onclick: () => route("audit", logs.at(-1).id)}, "更早记录")));
}

/** 用图谱关系联动显示版本、材料及具体来源。 */
function graphView(data) {
  const source = el("div", {});
  const options = el("div", {}, el("h3", {}, "规则材料"));
  const version = el("div", {}, el("h3", {}, "有效版本"), el("span", {class: "pill"}, data.version));
  for (const previous of data.edges.filter((entry) => entry.kind === "PREVIOUS_VERSION")) {
    version.append(el("p", {class: "meta"}, "前序版本 " + data.nodes.find((entry) => entry.id === previous.to).label));
  }
  const available = data.nodes.filter((entry) => entry.kind === "material");
  const choose = (material) => {
    for (const button of options.querySelectorAll("button")) button.setAttribute("aria-pressed", String(button.value === material.id));
    const entries = data.edges.filter((edge) => edge.from === material.id);
    source.replaceChildren(el("h3", {}, "原始出处"), ...entries.map((edge) => edge.kind === "CITES"
      ? el("p", {}, cite(edge.source))
      : el("p", {class: "meta"}, "已登记的别名 · " + data.nodes.find((entry) => entry.id === edge.to).label)));
  };
  for (const material of available) options.append(el("button", {class: "secondary", value: material.id,
    "aria-pressed": "false", onclick: () => choose(material)}, material.label));
  if (available.length) choose(available[0]);
  return el("div", {class: "graph"}, version, options, source);
}

/** 查看对应口径知识页、图谱及带出处的本机问答。 */
function wikiView() {
  const result = el("div", {class: "stack"});
  const demo = identity.tenantId === "pilot";
  const day = new Date();
  const today = new Date(day.getTime() - day.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
  return [panel("规则口径", form("打开 Wiki", [
    el("div", {class: "grid"}, field("客户编号", "customerId", {value: demo ? "DEMO-C1" : ""}),
      field("服务地区", "region", {value: demo ? "CN-SH" : ""}), field("生效日期", "asOf", {type: "date", value: today})),
  ], async (values) => {
    const query = Object.fromEntries(values);
    const data = await api("/wiki", {query});
    if (!data.version) {
      result.replaceChildren(panel("待人工核实", el("p", {}, data.openQuestions[0])));
      return;
    }
    const answer = el("div", {});
    result.replaceChildren(
      panel("知识图谱", snapshotStatus(data.snapshot), graphView(data)),
      panel("Wiki 条目", table(["材料", "规则原文", "出处"], data.pages.map((page) =>
        [page.name, page.excerpt, cite(page.source)]))),
      panel("引用问答", form("向本地模型提问", [field("规则问题", "question", {maxlength: 400,
        placeholder: "例如 服务确认回执需要几份？"})], async (question) => {
        const response = await api("/wiki/ask", {method: "POST", body: {...query, question: question.get("question")}});
        const items = response.answer.length ? response.answer : response.evidence || [];
        answer.replaceChildren(
          ...(response.openQuestions.length ? [el("p", {class: "notice warn"}, response.openQuestions.join(" "))] : []),
          ...items.map((entry) => el("div", {class: "notice"}, el("p", {}, entry.excerpt), cite(entry.source))));
      }), answer));
  })), result];
}

/** 管理租户、项目和账号，密钥只在创建后展示一次。 */
async function adminView() {
  const tenants = await api("/admin/tenants", {scoped: false});
  const tenantField = () => select("租户", "tenantId", tenants.map((item) => [item.id, item.name]));
  const createTenant = panel("新建租户", form("创建租户", [
    field("租户编号", "id", {maxlength: 64}), field("租户名称", "name", {maxlength: 100}),
  ], async (values) => {
    await api("/admin/tenants", {method: "POST", body: Object.fromEntries(values), scoped: false});
    await route("admin");
  }));
  const current = panel("现有租户", table(["编号", "名称"], tenants.map((entry) => [entry.id, entry.name])));
  if (!tenants.length) return [createTenant, current];
  const createProject = panel("新建项目", form("创建项目", [
    tenantField(), field("项目编号", "id", {maxlength: 64}), field("项目名称", "name", {maxlength: 100}),
  ], async (values, message) => {
    const result = await api("/admin/projects", {method: "POST", body: Object.fromEntries(values), scoped: false});
    notice("已创建项目 " + result.name, "", message);
  }));
  const createAccount = panel("分配分层用户", form("生成账号密钥", [
    tenantField(), field("账号代号", "userId", {maxlength: 64}),
    select("角色", "role", Object.entries(roleNames).filter(([key]) => key !== "SAAS_ADMIN")),
  ], async (values, message) => {
    const result = await api("/admin/users", {method: "POST", body: Object.fromEntries(values), scoped: false});
    notice("请复制此访问密钥交给该账号使用。", "", message);
    message.append(el("input", {readonly: true, value: result.token, "aria-label": "新生成的访问密钥"}));
  }));
  const accountTable = el("div", {});
  const viewAccounts = panel("租户账号", form("查看账号", [tenantField()], async (values, message) => {
    const tenantId = values.get("tenantId");
    const accounts = await api("/admin/users", {query: {tenantId}, scoped: false});
    accountTable.replaceChildren(table(["账号", "角色", "状态", "操作"], accounts.map((entry) =>
      [entry.id, roleNames[entry.role], entry.active ? "有效" : "已撤销", entry.active
        ? el("button", {class: "secondary", onclick: async (event) => {
          const button = event.currentTarget;
          if (!window.confirm("撤销此账号的访问权限？")) return;
          button.disabled = true;
          try {
            await api("/admin/users/" + encodeURIComponent(entry.id), {method: "DELETE", query: {tenantId}, scoped: false});
            button.closest("tr").children[2].textContent = "已撤销";
            button.replaceWith("—");
            notice("账号已撤销", "", message);
          } catch (error) {
            button.disabled = false;
            notice(error.message, "danger", message);
          }
        }}, "撤销") : "—"])));
  }), accountTable);
  return [el("div", {class: "grid"}, createTenant, current), el("div", {class: "grid"}, createProject, createAccount), viewAccounts];
}

const views = {admin: adminView, snapshot: snapshotView, import: importView, checks: checklistView,
  wiki: wikiView, external: externalView, audit: auditView};

byId("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  token = byId("token").value.trim();
  notice("", "", byId("login-error"));
  try {
    await signIn();
    byId("token").value = "";
  } catch (error) {
    signOut();
    notice(error.message, "danger", byId("login-error"));
  } finally {
    button.disabled = false;
  }
});
byId("logout").addEventListener("click", signOut);
byId("project").addEventListener("change", () => route(activeTab));
showHealth();
if (token) signIn().catch(signOut);
