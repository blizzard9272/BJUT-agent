# 北工大信息查询 Agent

个人资料与校园通知的一体化检索问答系统，产品版本取根 `VERSION`。当前唯一页面在 `frontend`，后端在 `backend/src`，采集和离线解析独立服务在 `services`。

保留资料导入/上传、更新/换版、门户水位增量与异常恢复、通知附件、原件/表格/图片/PDF位置来源、混合检索和持久会话。FAQ标准问答和资料停用/恢复已退出产品；旧数据及不可用值保持，不自动启用旧资料，版本/指纹/来源失效保护继续生效。

工程操作统一使用 `scripts/project.ps1`。当前机器日常配置为被忽略的 `var/config/personal.local.json`，入口 http://127.0.0.1:8094 。在代码根目录执行：

```powershell
.\scripts\project.ps1 -Action start
.\scripts\project.ps1 -Action status
.\scripts\project.ps1 -Action stop
```

start核对并启动已配置的本机基础设施和新后端；重复启动只读取已有自有实例。stop仅停止自有应用及采集器，数据库和模型保持运行。配置及身份缺失拒绝，详见 [安装与运行](docs/SETUP.md)。旧Personal日常控制代理已退出，原件保存在本轮before快照。

- [架构与源码地图](docs/ARCHITECTURE.md)
- [本机正式迁移交付、数据核验与回退](docs/maintenance/第一阶段正式迁移收口交付.md)
- [功能裁剪交付](docs/maintenance/功能裁剪与阶段收口交付.md)
- [产品整合目标](docs/校园多源问答系统整合方案_20261102.md)
- [版本管理与源码归档](docs/VERSION_CONTROL.md)

当前使用个人域与本地模型，运行状态、选定目标、原件、解析安装和模型仓库已归入var；新代码以非editable wheel运行。真实合成DOC断网转换、实际新生成问答及引用/会话、登录后的单条通知读取已通过技术验收，旧P/M原件与回退副本保留。用户人工验收正在进行，未启动第二阶段。完整离线包和新电脑部署不在本轮范围。当前技术结论见第一阶段正式收口独立核查。
