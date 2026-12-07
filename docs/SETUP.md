# 安装与运行

## 环境

后端 Python 3.11+；前端 Node.js 20.19+ 或 22.12+（具体范围见 package.json）；数据库 PostgreSQL + pgvector。完整产品启停使用 Windows PowerShell，旧 DOC 转换还需要明确配置的 WSL Office 环境。

唯一源码在 `backend/src`、`frontend`、`services/portal-collector` 和 `services/document-parser`。依赖安装与回归见根 README。前端构建使用 `npm --prefix frontend run build`；后端版本检查使用 `python scripts/release/package_backend.py`，追加 `--output var/releases/<新目录>` 可构建 wheel。

## 当前机器的 8094

```powershell
.\scripts\project.ps1 -Action start
.\scripts\project.ps1 -Action status
.\scripts\project.ps1 -Action stop
.\scripts\project.ps1 -Action parser-check
```

默认读取未提交的 `var/config/personal.local.json`，浏览器访问 http://127.0.0.1:8094 。本机配置直接指向 `backend/src`、`frontend/dist` 和两个服务源码。环境、数据库、原件、登录态和账本在 `var` 中保留。

start 校验数据库与进程身份后启动后端；stop 只停止自有应用/采集器，数据库保持运行。配置缺失、版本或目标身份不符、未知监听均拒绝。日志在 `var/state/personal/runtime/server.log`。

## 新机器配置

复制 `configs/deployment.example.json` 为本机 `var/config/personal.local.json`，逐项替换路径。运行描述文件的 `port` 设为 8094，`home` 绑定状态目录，`target` 指向已初始化的 `.pg.json`，并明确绑定资料空间及批次身份。

完整产品还需预先准备 PostgreSQL/pgvector、数据库凭据与目标描述、core/cloud 迁移、个人资料空间、运行/云授权/联网策略和独立解析器环境。数据库工具为 `scripts/ops/p1_database.py`、`p2_database.py`、`p3_database.py`；升级由 `upgrade_*.py` 提供；云迁移与授权由 `cloud_admin.py` 提供。操作前查看帮助并明确目标。当前没有将全套初始化封装成一键新机部署。

新克隆可执行前端构建与源码检查；完整回归套件保留在开发环境，不随当前源码发布。完整个人环境不能只复制示例 JSON 后启动。仓库不含原作者的数据库、云授权凭据或门户登录态。

解析器单独安装：设置 `BJUT_PYTHON`、`BJUT_PARSER_SOURCE_ROOT` 和全新的 `BJUT_PARSER_ROOT`，执行 `scripts/setup/parser.ps1`。已有安装只执行 `-CheckOnly`。

## 云模型与索引

从 `backend/.env.example` 建立本机 `backend/.env`，通过 `BJUT_ENV_FILE` 显式绑定。生成、Embedding、OCR 和联网凭据只在后端使用，不写入前端变量。

日常 Dense 使用北京地域 `text-embedding-v4` / 1024 维，OCR 使用 `qwen-vl-ocr-2025-11-20`。生成模型和端点必须匹配本机云策略。资料云授权与门户访问分别控制；索引重建和 OCR 会发送实际资料并计费。

当前参数为 BM25 10、Dense 10、融合 16、RRF 常数 60，两路等权。通过 `/api/runtime` 和 `/api/index-status` 核对实际参数、模型及索引，不能把冻结评测当作当前全库成绩。手工索引入口为 `project.ps1 -Action prepare-retrieval -Config var/config/personal.local.json`，执行前确认资料范围与费用，不通过清除账本绕过未知发送。

## 备份与恢复

先正常退出相关写入者，再使用 `project.ps1 -Action backup/restore` 和明确目标；恢复仅允许新名称及新目录。数据库备份还需配合原件、配置、授权及私有状态备份。Git 不能恢复运行数据。

整理前快照、历史脚本、实验与原型在本机 `var/archive/interview-20261207`，不进入 Git；旧发布快照仅用于回退。
