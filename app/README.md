# 入职材料核对 MVP

试点入口为 [127.0.0.1:8765](http://127.0.0.1:8765/)，内置「跨区域员工入职材料协同」演练项目。SaaS 管理员可创建租户及项目并分配账号。同租户业务成员按 L1–L6 权限使用工作台。数据库、模型和试点凭据位于本机 `data/`。

## 变更文件

| 内容 | 位置 |
| --- | --- |
| FastAPI 接入、鉴权与接口契约 | `onboarding/gateway.py`、`access.py`、`contracts.py` |
| 快照、版本、规则、Harness、人工复核、审计 | `onboarding/intake.py`、`versioning.py`、`rules.py`、`harness.py`、`review.py`、`audit.py` |
| 登录、业务工作台、管理界面、知识图谱 | `web/index.html`、`style.css`、`workbench.js` |
| 配置、启动、引导、合成导出 | `config.yaml`、`requirements.txt`、`Start-Pilot.ps1`、`onboarding/settings.py`、`cli.py`、`sample.py` |
| 交付与验收 | `README.md`、`verify.py`、`.gitignore` |

## 启动及自测

在 PowerShell 7 执行以下命令。当前电脑已初始化虚拟环境、模型、演练管理员和六层账号。

~~~powershell
Set-Location 'E:\人力资源项目\app'
pwsh -NoProfile -File .\Start-Pilot.ps1
.\.venv\Scripts\python.exe verify.py --live http://127.0.0.1:8765 --require-model
~~~

`verify.py` 使用独立数据库跑 50 单、租户和角色隔离、人工节点、导入失败、审计回滚、无来源模型输出和模型降级。加上 `--live` 会检查已运行服务及真实 Ollama 引用。脚本设置的驳回决策用于验证流程。

首次在其他电脑搭建时，使用 Python 3.11+ 和 `uv` 安装依赖，创建受保护的凭据目录后执行引导。无 Ollama 时可运行 `Start-Pilot.ps1 -RuleOnly`。已有本机 Ollama 按 [官方本地模式](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features) 配置并下载 `qwen2.5:1.5b`。本机便携包存于 `data/runtime`。

~~~powershell
uv venv .venv
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
.\.venv\Scripts\python.exe -m onboarding.cli bootstrap --demo --credentials-file .\data\private\pilot-access.json
.\.venv\Scripts\python.exe -m onboarding.cli example --output .\data\example-export.json
~~~

## 账号与操作

- `platform-admin` 管理租户、项目、角色分配和账号撤销。密钥在创建时显示一次。业务权限由单独的租户级账号持有。
- `demo-l3` 导入脱敏 JSON。一个项目的 `sourceRevision` 必须递增，规则原文、有效期和版本链已登记后按版本留存。空值表示缺失，`unconfirmed` 指出待核实字段。导出时间由源头提供，接收时间由服务端生成。
- `demo-l1` 在「缺项清单与复核」中输入 `1-50`。进入任意详情可以打印清单，并定位规则文档、页行和项次。
- `demo-l2` 可处理版本、责任、正式确认、人工队列和知识 Wiki。逐项复核可由 L1 或 L2 录入。待人工队列中的来源冲突由人工查证，并通过新导出补正。
- `demo-l2` 打开 Wiki 后，在默认演练口径下可问「服务确认回执需要几份？」。Harness 用客户、地区和有效版本限制检索范围，提供词项检索、Wiki 条目及可查询的规则关系。Ollama 选择引用，服务端回填来源原文。
- `demo-l5` 确认正式记录的对外口径，`demo-l6` 只能浏览通过对外确认的结果。`demo-l4` 可查看项目审计。
- `data/private/pilot-access.json` 包含当前演练账号的访问密钥，打开文件仅复制所用账号的 `token`。工作台只监听回环地址。

## 试点中的主要风险

真实导出的统一关联号、规则版本历史及原文位置决定能覆盖多少单。导出格式与脱敏由资料提供方先核准。快照缺时、版本冲突、缺稳定关联号或材料单位不一致会进入人工队列。

当前按单机试点部署，同一租户的授权业务角色能看到该租户全部项目，应用进程在 Windows 重启后须重新启动。业务数据接入、真实 50 单抽查和实际人工驳回率需要在项目试点中测定。

## 公网演练

`config.online.yaml` 启动独立实例，数据库在 `data/online`，只使用预置合成数据，导入接口关闭。此实例使用 `data/private/online-demo-access.json` 中的专用账号。可以只给试用者发所需角色的访问密钥，或用该实例的管理账号为每位试用者创建个人账号。

在当前电脑执行 `pwsh -NoProfile -File .\Start-OnlineDemo.ps1`。脚本用 Windows OpenSSH 建立 [localhost.run HTTPS 入口](https://localhost.run/docs/http-tunnels)，校验主机指纹，并在公网健康检查成功后打印可分享地址。入口依赖本机开机和隧道运行，服务商会定期更换免费地址。

~~~powershell
$url = .\Start-OnlineDemo.ps1
.\.venv\Scripts\python.exe verify.py --live $url --credentials .\data\private\online-demo-access.json --require-model
~~~

此轮新增 `config.online.yaml` 和 `Start-OnlineDemo.ps1`，并更新启动器、外部 HTTPS 检查及工作台提示。公网入口最容易因本机休眠、网络中断或域名轮换失效。
