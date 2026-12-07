# 运维入口

日常启停与状态检查统一使用 `scripts/project.ps1`。这里保留数据库创建/迁移、云授权、联网策略、备份恢复、索引及中断账本管理的必要工具，不包含其他演示服务启动器。

`local_services.py` 核对基础设施与进程身份；`cloud_admin.py` 管理明确目标的云授权；`web_service.py` 管理联网策略；`web_migrate.py`、数据库及 upgrade 脚本执行显式迁移。`candidate_ledger.py` 只读报告当前图的请求关联和额度，不启动候选应用。

backup/restore 使用 `asset_backup.py`，文件锁由 `operation_lock.py` 提供；恢复只能进入全新目标，失败现场保留。操作前读取帮助，并绑定明确的本机配置和目标。

历史试用、探针、演示和一次性迁移材料在本机 var/archive 内，不进入源码交付。
