# 跨区域员工入职材料协同

材料完整性提示助手使用 FastAPI、项目内 Harness 检索和本地 Ollama，生成带来源位置的缺件清单，供一线人员复核。

## 运行演练

在仓库根目录打开 PowerShell，使用 Python 3.11 或更高版本。首次运行会创建独立的演练账号和 50 单合成数据。

~~~powershell
cd app
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m onboarding.cli bootstrap --demo --credentials-file data/private/pilot-access.json
.\.venv\Scripts\python.exe verify.py
.\.venv\Scripts\python.exe -m onboarding.cli serve
~~~

打开 http://127.0.0.1:8765/ ，从本机生成的 data/private/pilot-access.json 取 demo-l1 的 token 登录并查看清单。demo-l2 可进入知识库和人工复核。

## 模型与验收

在本机启动 Ollama 并准备 config.yaml 指定的 qwen2.5:1.5b。保持工作台运行，在 app 目录另开终端执行以下命令，检查实际推理和来源引用。模型不可用时工作台进入检索降级模式。

~~~powershell
.\.venv\Scripts\python.exe verify.py --live http://127.0.0.1:8765 --require-model
~~~

[应用源码与工作台](app/) · [操作说明](app/README.md) · [部署说明](app/deploy/DEPLOY.md) · [项目文档](docs/) · [报价练习](报价练习/)
