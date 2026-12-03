# 公网部署手册（常驻服务器版）

目标：把「入职材料核对工作台」放到一台**常驻 Linux 服务器**上，提供固定 HTTPS 地址；本机关机后仍可访问。
与 `Start-OnlineDemo.ps1`（本机 localhost.run 隧道）的区别：那个入口依赖你的电脑开机，免费域名还会轮换，不满足本次要求。

## 一、前置条件（缺一项都装不上）

| 项 | 要求 | 说明 |
| --- | --- | --- |
| 服务器 | Ubuntu 22.04 / 24.04 或 Debian 12，**2 核 2GB 起**，有公网 IPv4 | 1.5B 模型推理需要余量；1GB 内存会 OOM |
| 登录方式 | SSH 密钥或密码 + sudo 权限 | 安装脚本以 root 运行 |
| 域名 | 一个 A 记录指向服务器公网 IP | 例：`demo.example.com` |
| 放行端口 | 入站 80、443 | 8766 / 11434 只监听回环，不要放行 |
| 出站网络 | 能访问 pypi、ollama.com、Let's Encrypt | 装依赖、拉模型、签证书 |

国内服务器要签发证书，域名需已备案，否则 80/443 会被拦截。用境外服务器则不需要备案。

## 二、一条命令安装

在 Windows 的 Git Bash（仓库根目录 `E:\人力资源项目\app`）：

```bash
bash deploy/push-to-server.sh root@<服务器IP> demo.example.com you@example.com
```

脚本会依次完成：装系统依赖 → 建 `onboarding` 运行用户 → 同步源码 → 建 venv 装依赖 → 装 Ollama 并拉 `qwen2.5:1.5b`
→ 生成 `/etc/onboarding/config.yaml`（源自 `config.online.yaml`，`public_demo: true`）→ `bootstrap --demo`
→ 装 systemd 服务并开机自启 → 配 Nginx 反代（回填 `X-Forwarded-Proto: https`）→ certbot 签证书并强制跳转
→ 只放行 80/443 → 本机健康检查。

也可分两步：先 `scp` 源码包上去，再在服务器执行

```bash
sudo bash /tmp/onboarding-src/deploy/install-server.sh --domain demo.example.com --email you@example.com
```

脚本可重复执行：账号、凭据、数据库已存在时自动跳过，不会覆盖。

## 三、部署变更清单（相对本机试点）

| 变更 | 位置 | 说明 |
| --- | --- | --- |
| 新增服务器安装脚本 | `deploy/install-server.sh` | 幂等，含依赖、Ollama、证书、防火墙 |
| 新增 systemd 服务 | `deploy/onboarding.service` | `Restart=always` + `enable`，开机自启、崩溃自愈 |
| 新增 Nginx 反代模板 | `deploy/nginx-onboarding.conf` | 硬编码 `X-Forwarded-Proto: https` |
| 新增快照刷新脚本 | `deploy/refresh-demo-snapshot.py` | 只追加快照，保留账号与审计 |
| 新增刷新定时器（可选） | `deploy/onboarding-refresh.{service,timer}` | 每周一 03:20，`--auto-refresh` 才启用 |
| 新增线上验收脚本 | `deploy/verify-online.sh` | 公网侧逐条核对 |
| 新增上传脚本 | `deploy/push-to-server.sh` | Windows 侧打包上传 |
| **未改动** | `config.online.yaml`、`onboarding/*`、`web/*` | 应用代码零改动，只换运行环境 |
| **不迁移** | 本机 `app/data/`、`.venv/`、旧库、日志、旧 token | 服务器上全新 bootstrap |

服务器上的路径：

```
/opt/onboarding/app          代码（root 只读）
/opt/onboarding/venv         Python 依赖
/etc/onboarding/config.yaml  线上配置（640 root:onboarding）
/var/lib/onboarding/         持久化数据 ← 备份这个目录
  ├── pilot.sqlite3          数据库（账号、快照、清单、审计）
  └── private/online-demo-access.json  试用账号 token（600）
```

## 四、验收命令

在服务器上跑（会从公网侧回打自己，等价于外部试用者视角）：

```bash
bash /opt/onboarding/app/deploy/verify-online.sh \
  https://demo.example.com \
  /var/lib/onboarding/private/online-demo-access.json
```

覆盖：首页与静态资源 200、HTTP→HTTPS 跳转、匿名读快照/清单 403、L3 线上导入 403、
`publicDemo=true`、`modelAvailable=true`，最后调用项目自带 `verify.py --live --credentials --require-model`。

单独跑项目验收：

```bash
cd /opt/onboarding/app
/opt/onboarding/venv/bin/python verify.py --live https://demo.example.com \
  --credentials /var/lib/onboarding/private/online-demo-access.json --require-model
```

预期输出：`Synthetic acceptance: 45/50 complete; 5 manual` 与 `Live HTTP ready, Ollama=True`。

## 五、试用账号领取方式

- 六层演练账号 `demo-l1` … `demo-l6` 与平台管理员 `platform-admin` 都在
  `/var/lib/onboarding/private/online-demo-access.json`，**只存在服务器上，不外发整份文件**。
- 按角色单个发放（每人只拿到自己要用的那一个）：

```bash
sudo -u onboarding /opt/onboarding/venv/bin/python - <<'PY'
import json
p="/var/lib/onboarding/private/online-demo-access.json"
k=json.load(open(p,encoding="utf-8"))
for name in ("demo-l1","demo-l2"):
    print(name, k[name]["token"])
PY
```

- 需要更多试用者时，用 `platform-admin` 的密钥在管理界面为每人单独建账号，而不是共用同一个 token——这样审计能定位到人。
- 管理员密钥不随试用账号发放；交付走当面/加密渠道，不要贴进聊天记录或工单。

## 六、演练快照到期后怎么刷新

合成快照的 `exportedAt` 超过 `max_snapshot_age_hours`（默认 168 小时 = 7 天）后会被判 `SNAPSHOT_STALE`：
问答会返回 `no_source`，复核动作会被要求先人工核查。这是设计行为，不是故障。

```bash
# 先演练，不写库
sudo -u onboarding ONBOARDING_CONFIG=/etc/onboarding/config.yaml \
  /opt/onboarding/venv/bin/python /opt/onboarding/app/deploy/refresh-demo-snapshot.py --dry-run

# 正式刷新
sudo -u onboarding ONBOARDING_CONFIG=/etc/onboarding/config.yaml \
  /opt/onboarding/venv/bin/python /opt/onboarding/app/deploy/refresh-demo-snapshot.py
```

刷新只做三件事：沿用已登记规则原文 → `sourceRevision + 1` → 用当前时间生成新导出并导入。
账号、角色、token、历史清单和历史审计**全部保留**，只在审计里新增一条 `snapshot.imported`。

需要自动刷新时，安装阶段加 `--auto-refresh`，会启用每周一 03:20 的定时器（`systemctl list-timers onboarding-refresh.timer`）。

## 七、最容易遇到的问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 公网打开就是 `403 请使用 HTTPS 地址访问工作台` | Nginx 没回填 `X-Forwarded-Proto: https`，或被 CDN 覆盖成 http | 检查 `nginx -T \| grep -i forwarded-proto`，必须是常量 `https` |
| 本地 `curl 127.0.0.1:8766` 正常，公网 502 | 应用只绑 `127.0.0.1`（`settings.py` 强校验），反代不在同机 | Nginx 必须与 FastAPI 同机；不要改 `server.host` |
| 应用起不来，日志 `Ollama 配置必须指向本机` | 配置里写了远程 Ollama、URL 带路径，或模型名带 `/`、含 `cloud` | `ollama.url` 只能是 `http://127.0.0.1:11434`，模型 `qwen2.5:1.5b` |
| `--require-model` 失败、`mode=retrieval_only` | Ollama 未启动或模型没拉下来 | `systemctl status ollama`；`ollama pull qwen2.5:1.5b`；再 `systemctl restart onboarding` |
| certbot 报 `Timeout during connect` | 域名没解析到本机、80 被封、或国内未备案 | `getent hosts 域名` 核对；放行 80；备案后再签 |
| 刷新脚本报 `SNAPSHOT_STALE`(409) 或 `规则历史冲突`(422) | 直接重跑 bootstrap 或用原始 `build_sample()` 导入 | 用 `refresh-demo-snapshot.py`，它会递增 revision 并沿用旧规则 |
| 服务器重启后 502 | 服务未 `enable`，或被 `StartLimitBurst` 停掉 | `systemctl is-enabled onboarding`；`journalctl -u onboarding -n 50` |
| 试用者说"登录后什么都点不动" | 该账号角色权限不足（如 `demo-l6` 只读对外口径） | 按 L1–L6 权限矩阵发放，别给 L1 发 L6 的 token |
| 上传后脚本报 `$\r: command not found` | Windows 换行符进了 shell 脚本 | `sed -i 's/\r$//' deploy/*.sh`（安装脚本已内置处理） |

## 八、备份与回滚

```bash
# 备份（数据库 + 凭据，唯一需要保留的目录）
sudo systemctl stop onboarding
sudo tar czf /root/onboarding-$(date +%F).tgz -C /var/lib onboarding
sudo systemctl start onboarding

# 回滚到上一版代码
sudo rsync -a --delete /root/onboarding-app-prev/ /opt/onboarding/app/
sudo systemctl restart onboarding
```

数据库是 SQLite（WAL 模式），**不要**在服务运行时直接 `cp`，先停服务或用 `sqlite3 .backup`。

## 九、本机已验证 / 未验证

已在本机用 `config.online.yaml` 起独立实例（端口 8767、独立数据库、`public_demo: true`）验证通过：

- 首页 200；带公网 Host 但无 `X-Forwarded-Proto` 时返回 403「请使用 HTTPS 地址访问工作台」，补上该头后 200；
- 匿名读 `/snapshot`、`/checklist` 均 403，L1 越权读 `/audit` 403；
- L3 调 `/import` 被拒 403（线上导入关闭）；
- L1 提交 1–50 号：50 条清单，45 条完整缺项、5 条转人工（45/50 验收口径达标）；
- 本机拉起 Ollama + `qwen2.5:1.5b` 后执行 `verify.py --live --credentials --require-model`：
  `Synthetic acceptance: 45/50`、`Ollama=True, mode=rag, citation_verified=True`（带出处的问答通过）；
- 快照刷新演练：revision 1→2，刷新后 `stale=False`、仍 50 单 45/5，账号 7 个与审计 66 条全部保留。

**未验证**：Linux 上的 systemd / Nginx / certbot / Ollama 安装与公网 HTTPS 链路——本机没有服务器、域名和 SSH 权限，
无法真机执行。拿到服务器后按第二节执行，并用第四节验收。

## 十、备选：WorkBuddy 云端沙箱（已上线，演示用）

演示入口由部署者单独提供。
（`sharecode` 是入口凭证，转发时必须带上，否则平台返回「链接不完整」。）

它用的是「发布为应用」，不是 `html-deploy`：后者只把单个自包含 HTML 传到 htmlcode.fun，
没有服务端进程，登录、缺项清单、审计、问答全都不存在；本项目需要后端，只能用「发布为应用」。

### 上线时踩到并已修掉的三个平台特性

| 现象 | 根因 | 处理 |
| --- | --- | --- |
| 所有 token 都 403，`/me` 也不认 | 平台反向代理用**自己的 JWT 覆盖了 `Authorization`**（收到的是 387 字符 `eyJhbGci...`） | `gateway.actor_for` 优先读 `X-Onboarding-Token`；`workbench.js` 与 `verify.py` 同时发两个头 |
| 冷启动后账号消失 | 沙箱不保留上传的 SQLite/JSON | `deploy/seed.py` 在启动时按 `seed_accounts.py` 重建 7 个演示账号并对齐密钥摘要 |
| 直接访问域名显示「链接不完整」 | 分享链接必须带 `sharecode` | 分发时给完整链接 |

### 启动方式

```bash
# 平台侧：language=python，installCmd=pip install -r requirements.txt
# startCmd=python3 deploy/online_entry.py
```

`online_entry.py` 把监听地址改成 `0.0.0.0:$PORT`（平台要求），并补 `X-Forwarded-Proto: https`
（平台代理终止 TLS，缺这个头会全站 403）。

### 这个实例仍然不满足的验收项

| 缺口 | 原因 |
| --- | --- |
| `verify.py --require-model` | 沙箱没有 ollama 进程，`/wiki/ask` 只剩检索，`answer` 为空 |
| 审计与账号长期留存 | 重新发布会回到种子状态，期间审计丢失 |
| 开机自启 / 证书 / 端口收紧 | 没有 SSH、systemd、Nginx 可操作 |

要过完整验收，仍需一台常驻服务器，按第一至六节执行。本机已验证 / 未验证的结论见第九节。
