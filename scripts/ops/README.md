# 运维工程入口

正式入口为根 scripts/project.ps1。backup/restore 调用这里唯一的 asset_backup.py；源目标必须明确，恢复只允许全新目标，失败现场保留。BJUT_INFRA_ROOT 指向基础设施运行根，BJUT_PG_BIN 为已有 PostgreSQL bin，BJUT_PG_PORT 为独立端口；不修改安装/集群或调用生产。

根 tools/*.py 与四个 Personal/tools 正式操作 Python 文件暂作薄代理，旧 P33.ps1/SetupAssets.ps1 转发新入口；旧历史脚本不批量改写。其余 P/M 阶段运维模块为兼容及恢复依赖，不能据此裸用旧默认目录启动/切换服务。Ollama/PG/Office 仍是显式外部安装，尚未完成最终基础设施迁移。
