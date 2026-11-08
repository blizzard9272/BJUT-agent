# 运维工程入口

正式入口为根 scripts/project.ps1。backup/restore 调用这里唯一的 asset_backup.py；源目标必须明确，恢复只允许全新目标，失败现场保留。BJUT_INFRA_ROOT 指向基础设施运行根，BJUT_PG_BIN 为已有 PostgreSQL bin，BJUT_PG_PORT 为独立端口；不修改安装/集群或调用生产。

第三阶段源码检查点仅发布正式运维工具：local_services管理基础设施身份和进程；cloud_admin管理云端授权；web_service管理持久联网配置；web_migrate及数据库/附件/会话升级脚本执行显式迁移；close_interrupted用于有依据的中断收口。操作均须使用明确的本机目标和当前授权，不从历史默认路径启动服务。

数据库模块p1_database/p1_restore/p2_database/p3_database保留为现有目标初始化、迁移及恢复依赖。文件锁由operation_lock提供，恢复账本编号显式绑定备份清单，不再导入演示环境。Ollama/PG/Office仍为显式配置的独立安装。

测试、模拟供应商、演示启动、试用配置、诊断探针、离线核验和一次性账本补记程序不随本版本发布；本机原文件与证据保留。源码提交不会自动启动服务、迁移数据库、生成索引或调用供应商。
