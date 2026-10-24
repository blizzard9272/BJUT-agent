# 安装与运行

## 支持范围

V0.1.0首先归档已在本机使用的Windows＋WSL个人内测源码。以下“日常启动”适用于已配置好的这台电脑。

**新克隆代码不包含数据库、模型权重、私有目标描述、登录态或原资料，也没有经过全新电脑一键部署验收。**不要把缺少这些状态误判成空库，或为了启动而重置原库。跨机器部署应安排独立的初始化/私有恢复任务。

## 依赖

- Windows PowerShell、Python 3.11环境；Python锁文件见`backend/requirements.lock.txt`。
- Node.js满足前端`package.json`的engines要求，使用各自`package-lock.json`。
- 原PostgreSQL 18.4＋pgvector 0.8.2本机集群、对应目标描述和凭据。
- WSL Ubuntu中的Ollama；既有本机模型和纯本地服务单元。
- P3.3采集器依赖Playwright及Microsoft Edge；校园网/VPN可用，登录由用户完成。

### 新环境准备源码依赖

这些命令会下载依赖，应在明确安排新环境部署后执行。本次归档没有执行安装或升级。

```powershell
python -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.lock.txt
npm --prefix frontend ci
npm --prefix work/P3_Intranet/Personal/frontend ci
npm --prefix work/P3_Intranet/Personal/portal ci
```

依赖安装不等于数据库和模型初始化。云模型配置仅可从`backend/.env.example`在本机另行准备，已有`.env`不得覆盖；内网个人版不通过填写云Key开放外发。

## 既有本机：P3.3日常启动

从`D:\SoftwareProjects\BJUT-agent`运行：

```powershell
# 1. 复用并核验原集群；不是初始化或迁移数据库。
.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'tools'); from p1_demo import ensure_database; ensure_database(); print('Original PostgreSQL ready')"

# 2. 仅恢复既有纯本地模型单元，不启动P3.2应用。
.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'tools'); from ollama_local import ensure_model; ensure_model(); print('Local Ollama ready')"

# 3. 仅启动P3.3应用及其采集器。
.\work\P3_Intranet\Personal\tools\P33.ps1 start
```

入口：**http://127.0.0.1:8094/**；门户：`/#portal`；资料管理：`/#materials`。

```powershell
.\work\P3_Intranet\Personal\tools\P33.ps1 status
.\work\P3_Intranet\Personal\tools\P33.ps1 stop
```

启动后在门户打开专用Edge，由用户登录，再检查连接并更新通知。自动更新默认保持原设置；本次初版整理没有启用它。关闭前端页面不会取消后台整轮任务；停止应用或关闭专用Edge会影响采集，应先取消或等待结束。

P33启动器历史`external_allowed=true`表示“实际禁止外发检查通过”。真实配置以`/api/runtime.external_allowed=false`、`local_model_only=true`为准，避免把检查字段反向解释。

### 只修改P3.3前端

```powershell
npm --prefix work/P3_Intranet/Personal/frontend run build
```

当前8094读取对应`frontend/dist`，仅页面修改构建后刷新即可。后端/采集器修改需要按既有身份核验流程安排维护重载；不要为页面样式调整关闭用户正在登录的浏览器。

## 保留的公网版

```powershell
.\tools\Rag.ps1 start
```

入口8092；同脚本支持`status`、`budget`、`stop`。该入口依赖其原有目标和授权配置，可能产生真实云模型/Embedding/网页调用。它不是内网个人版的备用入口。

## 私有状态与备份

以下是本机路径说明，不应纳入Git或源码ZIP：

- `work/P1_PostgreSQL/runtime/`：原PG程序、集群、凭据与日志。
- `work/P3_Intranet/Personal/runtime/`：个人目标/进程描述；目标实际正文和原件位置由描述文件决定，不推定在源码目录。
- `work/P3_Intranet/Personal/private/`：登录配置、许可、时间同步游标、基线、journal、来源待办等。
- 模型权重、账本、历史回执、上传原件和数据库备份。

完整私有备份必须保留数据库、原件、账本、检查点以及`time-sync-progress.json`、`baseline-time-sync-progress.json`、`time-sync-journal.json`、`source-verification-pending.json`的一致状态。登录profile单独私有保管，不随普通源码归档分享。

**本次只制作源码归档，不制作运行中数据库备份，不声称用源码ZIP可以恢复通知或登录态。**私有恢复只允许全新未使用目标；不得覆盖原库或用较旧账本覆盖新状态。
