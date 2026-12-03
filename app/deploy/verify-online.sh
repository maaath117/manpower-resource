#!/usr/bin/env bash
# 线上验收：从公网侧逐条核对安全口径与功能可用性。
# 用法：bash deploy/verify-online.sh https://demo.example.com /var/lib/onboarding/private/online-demo-access.json
# 依赖：curl、服务器上已装好的 venv（默认 /opt/onboarding/venv），可用 PY=/path/to/python 覆盖。
set -Eeuo pipefail

BASE="${1:-}"
CRED="${2:-}"
APP_DIR="${APP_DIR:-/opt/onboarding/app}"
PY="${PY:-/opt/onboarding/venv/bin/python}"
PROJECT_ID="dlg-fsg-onboarding"

[[ -n "$BASE" && -n "$CRED" ]] || { echo "用法：$0 <https 地址> <凭据文件>"; exit 2; }
[[ -f "$CRED" ]] || { echo "凭据文件不存在：$CRED"; exit 2; }
BASE="${BASE%/}"

pass=0; fail=0
ok()   { printf '  \033[1;32mPASS\033[0m %s\n' "$*"; pass=$((pass+1)); }
bad()  { printf '  \033[1;31mFAIL\033[0m %s\n' "$*"; fail=$((fail+1)); }
head2(){ printf '\n\033[1;36m%s\033[0m\n' "$*"; }

# 取单个角色的 token，避免把整份凭据打印到终端或日志。
token() { "$PY" -c "import json,sys;print(json.load(open(sys.argv[1],encoding='utf-8'))[sys.argv[2]]['token'])" "$CRED" "$1"; }

head2 "1. 首页与静态资源"
code=$(curl -s --noproxy '*' -o /tmp/verify-home.html -w '%{http_code}' "$BASE/")
[[ "$code" == 200 ]] && ok "首页 200" || bad "首页返回 $code"
grep -q "入职材料工作台" /tmp/verify-home.html && ok "首页标题正确" || bad "首页内容不符"
for asset in /assets/workbench.js /assets/style.css; do
  [[ $(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' "$BASE$asset") == 200 ]] \
    && ok "$asset 可访问" || bad "$asset 不可访问"
done

head2 "2. HTTP 强制跳转 HTTPS"
scheme_url="${BASE/https:/http:}"
code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' "$scheme_url/")
[[ "$code" == 301 || "$code" == 308 ]] && ok "HTTP 返回 $code 跳转" || bad "HTTP 返回 $code（应 301/308）"

head2 "3. 未登录不得读取业务数据"
body=$(curl -s --noproxy '*' "$BASE/api/v1/snapshot?projectId=$PROJECT_ID")
echo "$body" | grep -q '"code":"FORBIDDEN"' && ok "快照接口拒绝匿名访问" || bad "匿名可读快照：$body"
body=$(curl -s --noproxy '*' -X POST -H 'Content-Type: application/json' -d '{"rows":[1]}' \
  "$BASE/api/v1/checklist?projectId=$PROJECT_ID")
echo "$body" | grep -q '"code":"FORBIDDEN"' && ok "清单接口拒绝匿名访问" || bad "匿名可读清单：$body"

head2 "4. 线上导入必须被拒绝"
l3=$(token demo-l3)
code=$(curl -s --noproxy '*' -o /tmp/verify-import.json -w '%{http_code}' -X POST \
  -H "Authorization: Bearer $l3" -H 'Content-Type: application/json' \
  -d '{"deidentified":true,"batchId":"PROBE","sourceRevision":999,"exportedAt":"2030-01-01T00:00:00+00:00","rules":[],"records":[]}' \
  "$BASE/api/v1/import?projectId=$PROJECT_ID")
[[ "$code" == 403 ]] && ok "L3 导入被拒（$code）" || bad "导入未被拒绝，返回 $code"

head2 "5. 健康状态与模型"
health=$(curl -s --noproxy '*' "$BASE/api/v1/health")
echo "$health" | grep -q '"publicDemo":true' && ok "publicDemo 已开启" || bad "publicDemo 未开启"
echo "$health" | grep -q '"modelAvailable":true' && ok "Ollama 模型可用" || bad "模型不可用（问答将降级）"

head2 "6. 项目自带 live 验收（50 单 / 租户隔离 / 权限 / 带出处问答）"
if ( cd "$APP_DIR" && "$PY" verify.py --live "$BASE" --credentials "$CRED" --require-model ); then
  ok "verify.py --live --require-model 通过"
else
  bad "verify.py 未通过（看上方输出定位）"
fi

head2 "结果"
printf '  通过 %d 项，失败 %d 项\n' "$pass" "$fail"
[[ "$fail" -eq 0 ]] || exit 1
echo "  线上验收全部通过：$BASE"
