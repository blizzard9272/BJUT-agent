# 架构与源码地图

## 请求链路

浏览器由 FastAPI 同源提供前端静态文件。问题先绑定会话与请求身份，由 LangGraph 识别意图、决定本地或官网检索，再按证据覆盖生成回答。回答与引用经过当前版本、指纹、原文区间及来源检查后持久化；追问使用有界会话上下文。

本地检索按片段执行 BM25 与 Dense，等权 RRF 融合后回到父文档补读。索引维护复用相同输入的云向量缓存；缓存不可用时保留明确的降级状态。搜索官网与读取官网独立计量，公开搜索不携带本地全文。

## 模块边界

| 目录 | 职责 |
| --- | --- |
| `backend/src/main.py` | 当前产品组合、配置核验、服务生命周期 |
| `backend/src/agent` | 图编排、问题拆解、证据阅读与答案校验 |
| `backend/src/api` | 资料、会话、问答、门户与附件 HTTP 接口 |
| `backend/src/conversations` | 会话意图与有界上下文 |
| `backend/src/ingestion` | 网页/文件导入、换版、清洗与增量采集 |
| `backend/src/retrieval` | BM25、云向量、融合与索引状态 |
| `backend/src/documents` | 附件、媒体、原件与 OCR 调度 |
| `backend/src/persistence` | PostgreSQL、版本、引用、调用与恢复账本 |
| `backend/src/security` | 资料域、外发授权、凭据检查与网络边界 |
| `backend/src/integrations` | 云模型、Embedding、OCR 和采集器适配 |
| `services/portal-collector` | 独立浏览器进程，登录态只保存在本机 |
| `services/document-parser` | 独立解释器中的文档提取，OCR 由后端调度 |

## 唯一产品与运行状态

当前产品仅保留 `backend/src`、`frontend` 和上述两个服务。日常端口为 8094，统一入口为 `scripts/project.ps1`。`api/application.py` 是组合应用的共享接口实现，不是另一套独立部署。

运行数据、数据库工具、解析环境、配置、授权、日志和归档统一放在被忽略的 `var` 中。发布快照用于回退，不作为第二套开发源码。旧 P/M 演示、候选 worktree、历史原型及一次性实验退出源码交付。

## 一致性与边界

资料换版使旧片段和引用失效；附件同时绑定原件摘要、父通知和版本。未知调用发送保留 uncertain 状态，不自动重试并伪装为未计费。门户访问和资料云处理分别控制，门户凭据不会作为回答证据外发。

历史 FAQ 数据兼容保留，FAQ 维护及资料启停入口已退出产品。迁移和恢复须显式指定目标；Git 回退不等于数据库回退。
