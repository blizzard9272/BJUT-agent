# 测试与验证

## 离线回归

```powershell
.\scripts\test.ps1 -Python .\backend\.venv\Scripts\python.exe
# 仅后端
.\scripts\test.ps1 -Python .\backend\.venv\Scripts\python.exe -BackendOnly
```

统一命令执行后端 pytest、采集器 Node 测试、前端生产构建，任一步失败即返回非零。后端测试配置位于 `backend/pyproject.toml`；合成状态在 `var/test-results`，不会读取日常启动配置。模型协议主要使用 MockTransport，离线结果不代表真实生成质量。

覆盖资料导入、解析、清洗、换版、检索、索引、意图路由、会话、引用、媒体、OCR、云授权和失败恢复。需要隔离 PostgreSQL 的用例在缺少测试目标时明确跳过，不能把这些跳过项算作通过。测试目标必须为独立可丢弃数据库，不能填写日常目标。

## 真实 8094 验证

启动日常配置后核对 `/api/health`、`/api/runtime`、`/api/index-status`，再从浏览器验证资料列表、原文、会话提问、追问、引用和刷新。云问答、OCR、导入或索引重建可能计费；不通过删账本重复执行。

真实采集要求本人登录，不自动在已有门户账号上反复采集。DOC 转换、外部网站可达性和全库模型质量需分别验证，构建和离线回归不能代替这些结果。

## 源码检查与归档

```powershell
python scripts/release/archive_source.py --check
python scripts/release/archive_source.py --output var/releases/source-audit/review-source
```

归档工具核对必要入口、私有路径排除、常见凭据字面量、文件大小及逐文件哈希。输出为源码 ZIP 和清单，不包含数据库或登录态。此检查无法证明所有可能形式的隐私均已排除，提交前还应核对文件清单。
