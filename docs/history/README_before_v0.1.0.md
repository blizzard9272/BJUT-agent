# 北工大公开信息查询 Agent

## 当前 P2 公网 RAG（2026-10-19）

根目录PowerShell运行 `.\tools\Rag.ps1 start`，唯一公网RAG入口 **http://127.0.0.1:8092**；检查／累计账本／停止用同一脚本的status／budget／stop。当前为真实PostgreSQL＋pgvector及LangGraph StateGraph、LangChain模型／工具接口；已有外部调用授权与累计记账状态保持，预算限制关闭。`/api/runtime`核对engine=langgraph-stategraph、schema=p2_0002；普通启动复用文档向量，不自动迁移／清空会话。

已完成实现、重启与备份恢复技术自检，仍待主控复核和人工内容／引用／PDF阅读顺序／视觉验收。保留原招生问句及跨资料回答限制；不接内网、Ubuntu或新FAQ，不提交推送。当前资料包含三份明确测试文件。完整命令、状态迁移、调用用量、失败及5分钟人工步骤见[P2交付](work/P2_LangGraph/交付与验收.md)。

以下M6.1及更早内容为历史说明，不作为当前公网RAG入口。


M6.1 本机演示：最新 FastAPI 0.6.1 同源提供构建后的 Vue、业务 API、Swagger、原件下载与 PDF 对应物理页。沿用 SQLite 和现有界面。

在 `D:\SoftwareProjects\BJUT-agent` 的 PowerShell 中运行：

```powershell
.\tools\Demo.ps1 start
```

默认唯一入口：**http://127.0.0.1:8088**。资料管理为 `/#materials`，标准问答维护为 `/#materials/faqs`，Swagger 为 `/docs`。

停止、检查和显式重置：

```powershell
.\tools\Demo.ps1 status
.\tools\Demo.ps1 stop -CheckOnly
.\tools\Demo.ps1 stop
.\tools\Demo.ps1 reset
.\tools\Demo.ps1 start
```

如本机脚本策略阻止执行，可使用单条命令：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\Demo.ps1 start
```

`start -Port 8090` 可显式选其他空闲端口；占用即拒绝，不自动换端口，不结束其他进程。已运行实例先校验 PID／创建时间、实例、应用与构建版本，再复用；源码变化时须先停止自己的实例再启动。8001／5173 保留，不作为演示端口。

首次启动从 `backend/data/bjut.sqlite3` 和整个 `uploads` 建立校验过的完整备份；使用 `work/M6.1/demo/data` 持久副本，**每次启动保留后续编辑**。`reset` 必须在停止后显式运行，从首次冻结的 `baseline` 恢复，并将当前副本完整保存在 `data-before-reset-*`。它不会从后来变化的正式库重新取样，也不会删除旧副本。

演示数据初始为正式备份中的 6 篇资料／2 条旧网页 FAQ，未加入历史验收模拟 FAQ。自由问答使用真实本地检索；**真实模型调用在该入口关闭，有依据时显示未启用原因和依据，不展示模拟答案**。FAQ 直接读取标准答案。正常 `main:app` 仍保留原有后端环境／`.env` 模型接入能力；真实小样本和正式启用后续单独授权。

使用现有 `backend/.venv`、Node.js 与 `frontend/node_modules`；启动只执行本地 `npm run build`，不安装或升级依赖。每次新启动保存独立构建快照，避免运行中混用新旧 JS/CSS。服务只绑定 127.0.0.1，无登录或公网部署。Swagger UI 沿用 FastAPI 默认 CDN，主业务页面与资产本机提供。

技术自检、人工清单、迁移／恢复演练见 [M6.1 交付与验收](work/M6.1/交付与验收.md)；[正式升级与恢复方案](work/M6.1/正式升级与恢复方案.md)尚未执行。当前仅完成 M6.1 技术阶段，不代表整个首版人工内容／引用／视觉验收完成。
