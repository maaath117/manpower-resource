#!/usr/bin/env bash
# 在 Windows（Git Bash）上执行：打包源码 → 上传 → 远端安装。
# 不含本机 data/、.venv/、日志与旧凭据，符合「不迁移本机数据」的约束。
#
# 用法：
#   bash deploy/push-to-server.sh root@1.2.3.4 demo.example.com you@example.com
set -Eeuo pipefail

TARGET="${1:-}"; DOMAIN="${2:-}"; EMAIL="${3:-}"
[[ -n "$TARGET" && -n "$DOMAIN" ]] || { echo "用法：$0 <user@host> <域名> [证书邮箱]"; exit 2; }

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TGZ="$(mktemp -t onboarding-XXXXXX.tgz)"

echo "==> 打包源码（排除 data / .venv / 缓存 / 日志）"
tar czf "$TGZ" -C "$APP_DIR" \
  --exclude='./data' --exclude='./.venv' --exclude='./.uv-cache' \
  --exclude='__pycache__' --exclude='*.log' --exclude='./data/*' .

echo "==> 上传到 $TARGET"
scp -q "$TGZ" "$TARGET:/tmp/onboarding-src.tgz"

echo "==> 远端解包并安装"
ssh -t "$TARGET" "set -e
  rm -rf /tmp/onboarding-src && mkdir -p /tmp/onboarding-src
  tar xzf /tmp/onboarding-src.tgz -C /tmp/onboarding-src
  sudo bash /tmp/onboarding-src/deploy/install-server.sh --domain '$DOMAIN' --email '$EMAIL'"

rm -f "$TGZ"
echo "==> 完成：https://$DOMAIN/"
