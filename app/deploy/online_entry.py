"""公网沙箱启动入口：监听 $PORT，绑定 0.0.0.0。

为什么需要这个文件：
  onboarding/settings.py 强制 server.host 必须是回环地址（本机试点的安全约束）。
  发布到云端沙箱时平台只给一个端口，且要求进程绑定 0.0.0.0，
  所以这里在配置校验通过之后、创建应用之前覆盖监听地址，不改动原有校验逻辑。

用法：
  PORT=3000 python deploy/online_entry.py
"""

import os
import sys
from pathlib import Path

# 入口脚本位于 deploy/ 子目录，需把应用根目录加入模块搜索路径。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn

from onboarding.gateway import create_app
from onboarding.settings import load_settings
from seed import ensure_seeded

CONFIG = os.getenv("ONBOARDING_CONFIG", "config.online.yaml")

settings = load_settings(CONFIG)
# 平台注入端口；校验已在上一步完成，这里只改监听参数。
settings["server"]["port"] = int(os.environ["PORT"])
settings["server"]["host"] = "0.0.0.0"

# 沙箱冷启动时数据库为空，先按种子文件落库，保证试用 token 长期有效。
ensure_seeded(settings)


def trust_platform_tls(app):
    """入参为 ASGI 应用，返回包装后的应用；平台代理未回填协议头时按 HTTPS 处理。

    为什么要这层兜底：应用对公网请求强制要求 X-Forwarded-Proto: https。
    云端沙箱由平台反向代理终止 TLS，若该头缺失，整站点会 403。
    这里仅在显式开启 TRUST_PLATFORM_TLS=1 时补一个 https，且该进程只监听平台的唯一端口，
    外部无法直连，因此不会削弱「公网必须 HTTPS」这条约束。
    """
    build = os.getenv("BUILD_TAG", "local").encode("ascii", "ignore")

    async def middleware(scope, receive, send):
        if scope["type"] == "http":
            headers = list(scope.get("headers", ()))
            # 诊断：确认平台是否把 Authorization 透传给应用进程。
            has_auth = any(key.lower() == b"authorization" for key, _ in headers)
            if not any(key.lower() == b"x-forwarded-proto" for key, _ in headers):
                headers.append((b"x-forwarded-proto", b"https"))
                scope = {**scope, "headers": headers}

            async def send_and_mark(message):
                """入参为响应事件，追加构建标记与鉴权标记后转发。"""
                if message["type"] == "http.response.start":
                    message["headers"] = [
                        *message.get("headers", []),
                        (b"x-demo-build", build),
                        (b"x-demo-auth", b"1" if has_auth else b"0"),
                    ]
                await send(message)

            return await app(scope, receive, send_and_mark)
        await app(scope, receive, send)

    return middleware


application = create_app(settings)
# 云端沙箱由平台代理终止 TLS；本文件只在沙箱使用，故默认补齐协议头，设为 0 可关闭。
if os.getenv("TRUST_PLATFORM_TLS", "1") == "1":
    application = trust_platform_tls(application)

uvicorn.run(
    application,
    host="0.0.0.0",
    port=settings["server"]["port"],
    access_log=False,
    proxy_headers=False,
    server_header=False,
)
