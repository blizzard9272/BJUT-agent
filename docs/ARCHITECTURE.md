# 当前产品源码与边界

```text
backend/src/main.py       个人产品组合与显式部署配置
backend/src/agent/        图、检索规划、证据与回答保护
backend/src/api/          资料/问答/会话/门户/附件接口
backend/src/persistence/  PG、历史表/回执与版本存储
backend/src/documents/    文件/PDF/附件协议；只读历史可用性目录
backend/src/ingestion/    导入、更新/换版、门户增量与恢复
backend/src/retrieval/    关键词/向量融合与来源校验
backend/src/parsing/      独立worker适配
backend/src/core/         路径、版本、进程身份和启动
backend/src/security/    资料域、外发和原件保护
frontend/                唯一Vue页面
services/portal-collector/src/  精确目的地与独立浏览器进程
services/document-parser/src/  离线格式提取唯一实现
scripts/{dev,setup,ops,release}/ 工程操作
configs/                 只提交部署示例，不提交真实配置
```

用户问题→有界会话上下文→本地证据检索/补读→本机模型（隔离自检用替身）→逐条版本/指纹/来源校验→答案与出处持久化。门户仍独立增量水位与断点，正常问答不自动采集；附件保留父通知、原件SHA、版本、页/表格/图片定位及仅原件边界。

FAQ产品实现、默认答案、维护/复核接口和页面已移除，旧URL明确410；历史FAQ及相关表/revision不删除，更新/换版不再写它们。document_status模块仅保留历史状态表兼容及只读资料版本目录，不再提供状态变更服务；原enabled=false仍退出检索/下载/来源，不能通过旧接口恢复。status_revision、内容revision、父子绑定、原件摘要和来源失效保护保留。

根VERSION发布目标、pyproject固定版本和运行包/前端版本分层校验，未来升版需人工同批更新，不声称自动同步。旧work中PG/模型/Office/原件/登录态为显式外部运行依赖；兼容控制代理待维护窗口退出，不声称零work依赖或已生产切换。范围、自检、缺口和原件见maintenance/功能裁剪与阶段收口交付.md。
