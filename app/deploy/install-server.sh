#!/usr/bin/env bash
# 服务器端一次性安装脚本（Ubuntu 22.04 / 24.04，Debian 12 亦可）。
# 职责：系统依赖 → 应用用户 → 代码 → Python venv → Ollama + qwen2.5:1.5b
#      → 持久化数据目录 → bootstrap --demo → systemd 开机自启与故障重启 → Nginx HTTPS 反代。
# 幂等：可重复执行；已存在的账号、凭据、数据库不会被覆盖。
set -Eeuo pipefail

APP_DIR=/opt/onboarding/app          # 代码目录，只读运行
VENV_DIR=/opt/onboarding/venv        # 独立虚拟环境
DATA_DIR=/var/lib/onboarding         # 持久化业务数据（数据库 + 凭据），唯一需要备份的目录
CONF_DIR=/etc/onboarding             # 线上配置
RUN_USER=onboarding                  # 运行身份，非 root
SERVICE=onboarding

DOMAIN=""
EMAIL=""
SOURCE_DIR=""
SKIP_TLS=false
AUTO_REFRESH=false

log()  { printf '\n\033[1;36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m[警告] %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31m[失败] %s\033[0m\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：sudo bash deploy/install-server.sh --domain <域名> --email <证书邮箱> [选项]

必填：
  --domain   已解析到本机公网 IP 的域名，例如 demo.example.com
  --email    Let's Encrypt 到期通知邮箱

可选：
  --source   应用源码目录，默认取脚本上一级目录
  --skip-tls 暂不申请证书（仅内网/自签场景）；注意：公网演示实例在非 HTTPS 下会主动返回 403
  --auto-refresh 额外启用每周演练快照自动刷新定时器
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --email)  EMAIL="${2:-}";  shift 2 ;;
    --source) SOURCE_DIR="${2:-}"; shift 2 ;;
    --skip-tls) SKIP_TLS=true; shift ;;
    --auto-refresh) AUTO_REFRESH=true; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1" ;;
  esac
done

[[ $(id -u) -eq 0 ]] || die "请用 root 或 sudo 执行"
[[ -n "$DOMAIN" ]] || { usage; die "缺少 --domain"; }
[[ -n "$SOURCE_DIR" ]] || SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ -f "$SOURCE_DIR/onboarding/gateway.py" ]] || die "源码目录不正确：$SOURCE_DIR"
if [[ "$SKIP_TLS" == false && -z "$EMAIL" ]]; then usage; die "申请证书需要 --email"; fi

# ---------- 1. 预检 ----------
log "预检：系统、内存、源码"
command -v apt-get >/dev/null || die "本脚本面向 Debian/Ubuntu；其他发行版请按 DEPLOY.md 手工安装"
. /etc/os-release
warn "目标系统：${PRETTY_NAME}"
MEM_MB=$(awk '/MemTotal/{printf "%d", $2/1024}' /proc/meminfo)
[[ "$MEM_MB" -ge 1800 ]] || warn "内存仅 ${MEM_MB}MB，qwen2.5:1.5b 推理可能 OOM；建议 ≥ 2GB"
RESOLVED=$(getent hosts "$DOMAIN" | awk '{print $1; exit}' || true)
if [[ -z "$RESOLVED" ]]; then
  warn "域名 $DOMAIN 未解析；请先配置 A 记录，否则证书签发会失败"
else
  warn "域名 $DOMAIN 解析到 $RESOLVED"
fi

# ---------- 2. 系统依赖 ----------
log "安装系统依赖（python3 / nginx / certbot / rsync）"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx rsync curl ca-certificates certbot python3-certbot-nginx >/dev/null

# ---------- 3. 运行用户与目录 ----------
log "创建运行用户与持久化目录"
if ! id -u "$RUN_USER" >/dev/null 2>&1; then
  useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin "$RUN_USER"
fi
install -d -m 750 -o "$RUN_USER" -g "$RUN_USER" "$DATA_DIR"
install -d -m 700 -o "$RUN_USER" -g "$RUN_USER" "$DATA_DIR/private"   # 凭据目录仅运行用户可读
install -d -m 755 "$CONF_DIR"
install -d -m 755 /opt/onboarding

# ---------- 4. 代码（不含本机 data / .venv / 缓存） ----------
log "同步应用代码到 $APP_DIR"
# 只同步源码；本机数据库、旧凭据、虚拟环境、日志一律不带过去。
rsync -a --delete \
  --exclude 'data/' --exclude '.venv/' --exclude '.uv-cache/' \
  --exclude '__pycache__/' --exclude '*.log' --exclude '.git/' \
  "$SOURCE_DIR/" "$APP_DIR/"
chown -R root:root "$APP_DIR"
# Windows 上编辑过可能带 CRLF，避免脚本在 Linux 上出现 $\r 报错。
find "$APP_DIR/deploy" -name '*.sh' -exec sed -i 's/\r$//' {} +

# ---------- 5. Python 依赖 ----------
log "创建虚拟环境并安装 Python 依赖"
[[ -x "$VENV_DIR/bin/python" ]] || python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
"$VENV_DIR/bin/python" -m pip install --quiet -r "$APP_DIR/requirements.txt"
"$VENV_DIR/bin/python" -c "import fastapi, uvicorn, yaml, httpx" || die "Python 依赖安装失败"

# ---------- 6. Ollama 与本机模型 ----------
log "安装 Ollama（仅监听 127.0.0.1）"
if ! command -v ollama >/dev/null 2>&1; then
  curl -fsSL https://ollama.com/install.sh | sh
fi
systemctl enable --now ollama
# 等 Ollama 起来，最多 60 秒；失败不阻断安装，但会明确告警（工作台可降级运行）。
for _ in $(seq 1 30); do
  curl -fsS -m 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1 && break
  sleep 2
done
if ! curl -fsS -m 5 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  warn "Ollama 未就绪，模型问答将降级为 retrieval_only；稍后执行：ollama pull qwen2.5:1.5b"
else
  log "拉取本地推理模型 qwen2.5:1.5b（约 1GB，首次较慢）"
  ollama pull qwen2.5:1.5b || warn "模型拉取失败，稍后重试：ollama pull qwen2.5:1.5b"
fi

# ---------- 7. 线上配置 ----------
log "生成线上配置（源自 app/config.online.yaml，public_demo: true）"
# 数据库指向持久化目录；其余口径沿用仓库里的线上模板，不做本地改写。
sed "s#^  database:.*#  database: ${DATA_DIR}/pilot.sqlite3#" "$APP_DIR/config.online.yaml" > "$CONF_DIR/config.yaml"
chown root:"$RUN_USER" "$CONF_DIR/config.yaml"
chmod 640 "$CONF_DIR/config.yaml"
grep -q 'public_demo: true' "$CONF_DIR/config.yaml" || die "配置缺少 public_demo: true，线上导入未被关闭"

# ---------- 8. 引导演练账号（只执行一次） ----------
CRED_FILE="$DATA_DIR/private/online-demo-access.json"
if [[ -f "$CRED_FILE" ]]; then
  log "凭据文件已存在，保留现有账号与审计，跳过 bootstrap"
else
  log "初始化平台管理员、L1–L6 演练账号与 50 单合成快照"
  sudo -u "$RUN_USER" env ONBOARDING_CONFIG="$CONF_DIR/config.yaml" \
    "$VENV_DIR/bin/python" -m onboarding.cli bootstrap --demo --credentials-file "$CRED_FILE"
  chmod 600 "$CRED_FILE"
fi

# ---------- 9. systemd：开机自启 + 故障重启 ----------
log "安装 systemd 服务（开机自启 + 崩溃自动重启）"
install -m 644 "$APP_DIR/deploy/onboarding.service" "/etc/systemd/system/${SERVICE}.service"
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null
systemctl restart "$SERVICE"
sleep 3
systemctl is-active --quiet "$SERVICE" || { journalctl -u "$SERVICE" -n 40 --no-pager; die "服务未启动"; }

# ---------- 10. Nginx 反向代理 ----------
log "配置 Nginx 反向代理（回填 X-Forwarded-Proto: https）"
sed "s/__DOMAIN__/${DOMAIN}/g" "$APP_DIR/deploy/nginx-onboarding.conf" > /etc/nginx/sites-available/onboarding.conf
ln -sf /etc/nginx/sites-available/onboarding.conf /etc/nginx/sites-enabled/onboarding.conf
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

if [[ "$SKIP_TLS" == true ]]; then
  warn "跳过证书签发：此时公网访问会被应用以 403「请使用 HTTPS 地址访问工作台」拒绝，属预期行为"
else
  log "签发并自动续期 Let's Encrypt 证书"
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect
  systemctl reload nginx
fi

# ---------- 11. 防火墙：只放 80/443 ----------
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 'Nginx Full' >/dev/null
  warn "已放行 80/443；8766 与 11434 仅监听回环，不需要也不允许对外放行"
fi

# ---------- 12. 自检 ----------
log "本机健康检查"
curl -fsS -m 5 http://127.0.0.1:8766/api/v1/health || die "应用健康检查失败"
log "端口监听面（确认 8766 / 11434 只在 127.0.0.1）"
ss -lntp | grep -E ':(8766|11434)\b' || true

if [[ "$AUTO_REFRESH" == true ]]; then
  log "启用每周演练快照刷新定时器"
  install -m 644 "$APP_DIR/deploy/onboarding-refresh.service" /etc/systemd/system/
  install -m 644 "$APP_DIR/deploy/onboarding-refresh.timer" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now onboarding-refresh.timer
fi

cat <<EOF

$(printf '\033[1;32m安装完成\033[0m')
  访问地址     https://${DOMAIN}/
  服务名       ${SERVICE}（systemctl status ${SERVICE}）
  数据目录     ${DATA_DIR}（备份这个目录即可）
  凭据文件     ${CRED_FILE}（仅服务器内可读）
  下一步       在服务器执行：bash ${APP_DIR}/deploy/verify-online.sh https://${DOMAIN} ${CRED_FILE}
EOF
