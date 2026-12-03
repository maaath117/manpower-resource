"""读取试点配置并约束本地服务边界。"""

import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parents[1]  # 以应用目录为基准，启动位置不影响数据路径。


def load_settings(path=None):
    """入参为可选 YAML 路径，返回配置字典，配置不安全或缺失时直接拒绝启动。"""
    filename = Path(path or os.getenv("ONBOARDING_CONFIG", ROOT / "config.yaml"))  # 测试和部署可指定独立配置。
    config = yaml.safe_load(filename.read_text(encoding="utf-8"))
    server, storage, ollama = (config[key] for key in ("server", "storage", "ollama"))
    endpoint = urlsplit(ollama["url"])
    # 仅接受数字回环地址，拒绝 DNS、代理重定向及云模型命名。
    if (endpoint.scheme != "http" or not ipaddress.ip_address(endpoint.hostname or "0.0.0.0").is_loopback
            or endpoint.username or endpoint.password or endpoint.path not in ("", "/")
            or endpoint.query or endpoint.fragment or "cloud" in ollama["model"].casefold()
            or "/" in ollama["model"]):
        raise ValueError("Ollama 配置必须指向本机和本地模型")
    ollama["url"] = ollama["url"].rstrip("/")
    storage["database"] = (filename.resolve().parent / storage["database"]).resolve()
    if not ipaddress.ip_address(server["host"]).is_loopback:
        raise ValueError("应用只绑定本机，远程访问须通过受管 HTTPS 入口")
    server.setdefault("public_demo", False)  # 现有本机环境继续按原导入权限运行。
    if type(server["public_demo"]) is not bool:
        raise ValueError("public_demo 必须为布尔值")
    for section, keys in ((server, ("port", "max_body_bytes", "requests_per_minute")),
                          (storage, ("max_snapshot_age_hours", "review_hours")),
                          (ollama, ("timeout_seconds", "context_sources"))):
        if any(type(section[key]) is not int or section[key] <= 0 for key in keys):
            raise ValueError("端口和运行上限必须为正整数")
    if server["port"] > 65535 or ollama["context_sources"] > 12:
        raise ValueError("端口或检索条数超出支持范围")
    return config
