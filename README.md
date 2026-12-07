# 北工大信息查询 Agent

基于 **LangGraph + FastAPI + 混合 RAG** 的校园多源信息问答系统，将分散的校内通知、公开官网、文件附件和配图组织为可检索、可引用的证据，支持自然语言查询与多轮追问。

**项目定位**：解决“通知在哪里、具体要求是什么、答案依据哪段原文”的信息查找问题。当前为单用户本地运行的工程原型，产品版本 `0.1.0`，统一入口端口 **8094**。

快速导航：[系统架构](#系统架构) · [评测与测试结果](#评测与测试结果) · [运行与部署](#运行与部署) · [已知限制与项目状态](#已知限制与项目状态)

## 业务场景与核心功能

例如，用户询问“为纪念红军长征胜利90周年，有没有举办什么活动？”：系统从已入库通知中检索相关活动，补读来源正文，按证据列出活动并提供引用；涉及图片时展示对应配图，未找到的报名方式或时间保留为待确认事项。

| 能力 | 实现与业务价值 |
| --- | --- |
| 多源资料管理 | 网页导入、文件上传、门户采集；保存来源、内容版本、原件指纹和附件关联，支持更新与换版 |
| 多轮检索问答 | LangGraph 编排意图识别、本地取证、按需官网补查、回答与引用校验，支持同会话追问 |
| 混合检索与补读 | BM25Plus 与 Dense 双路召回，经 RRF 融合后回到父文档补读，兼顾通知名称、编号与自然语言表述 |
| 图文混排与附件取证 | DOM 段落锚定、配图审核与绑定、图片描述检索；PDF、Office、表格与图片解析，按需使用云端 OCR |
| 正文清洗与元数据 | 将发布信息、落款等提取为元数据，正文移除署名和上一篇/下一篇导航；保留原文区间及业务日期、条件、名单与附件说明 |
| 可追溯回答 | 引用关联来源文档、内容版本、原文区间或 PDF 页码，提供原文和附件回看；资料换版后校验旧引用 |
| 运行与失败恢复 | 资料外发授权、索引版本核验、向量缓存、请求与费用账本、失败回放及显式重试 |

## 技术栈

| 层次 | 技术 |
| --- | --- |
| 交互与 API | Vue 3、Vite、Python 3.11+、FastAPI |
| Agent 编排 | LangGraph、LangChain、OpenAI 兼容模型接口 |
| 检索与存储 | PostgreSQL、pgvector、BM25Plus、jieba、RRF |
| 采集与解析 | Node.js、Playwright、独立文档解析进程、云端 OCR |
| 工程验证 | pytest、Node.js Test Runner、前端生产构建、源码打包检查 |

日常 Dense 使用阿里云百炼 **`text-embedding-v4` / 1024 维**，OCR 使用 `qwen-vl-ocr-2025-11-20`；生成模型及服务端点通过后端本机环境与云策略配置，凭据不进入前端或版本库。

## 系统架构

```mermaid
flowchart TD
    UI[Vue 3：会话、资料、原文与配图] --> API[FastAPI：请求与会话管理]
    API --> Intent[LangGraph：意图识别与路由]
    Intent --> Local[本地 BM25Plus + Dense → RRF]
    Intent --> Web[按需官网搜索与页面读取]
    Local --> Read[父文档补读与证据组织]
    Web --> Read
    Read --> Answer[模型生成、来源与引用校验]
    Answer --> UI
    Input[网页、门户通知、上传文件] --> Ingest[采集、解析、正文清洗与版本管理]
    Ingest --> Store[(PostgreSQL / pgvector)]
    Store --> Local
    Ingest --> Media[附件、段落配图绑定与按需 OCR]
    Media --> Read
```

**检索参数**：BM25 Top10、Dense Top10，两路等权 RRF，常数 `60`，融合最多返回 `16` 个片段。日常链路未启用重排序；检索候选再经过原文阅读与上下文组织后用于回答。

**证据处理**：事项覆盖判断用于提示模型检查缺项，已读取原文不会仅因未逐字命中事项名称而被排除；文档身份、版本和引用位置继续校验。正文清洗保留原始采集件及字符定位，元数据不自动全部拼入向量输入。

**进程边界**：FastAPI 同源提供前端；门户采集器和文档解析器独立运行。浏览器登录态保存在本机，门户访问权限与资料云处理授权分别控制。详见 [架构说明](docs/ARCHITECTURE.md)。

## 评测与测试结果

以下为已保存验证记录的摘要，按实验范围分别报告。专项检索、输入回放、真实问答与自动化测试使用不同口径，不合并为“系统准确率”。

| 验证范围 | 结果 | 口径与边界 |
| --- | --- | --- |
| 图文混排专项，2026-12-03 | **39 道检查题**：精准配图 17、描述检索 7、去重展示 6、引用与护栏 9 | 来自 12 篇含图通知、27 张图的检索与展示评测，属于回归验证 |
| 片段精准配图 | Precision **86.7%**，Recall **76.5%** | 17 题；仍有 2 题返回错图，尚需改进段落绑定与选图 |
| 人工图片描述检索对照 | Recall@5 **42.9% → 100.0%**，提高 **57.1 个百分点** | 同一组 7 题，比较加入人工描述前后；属于小样本专项收益 |
| 配图展示与引用 | 6 题重复图和超限均为 0；9 题历史引用失效为 0 | 检查检索与展示路径，不代表全量生成回答均无误拒 |
| 按需 OCR | 27 张图中 **24 张（88.9%）**通过原图展示路径免于 OCR | 该样本的免 OCR 占比，不作为全库调用量下降比例 |
| 清洗与原文定位 | 修复版本中，原冻结评测所需 **157/157 个事实**仍有可用来源 | 检查全清洗索引及可引用元数据中的证据可用性，属于检索前提验证 |
| 清洗视图审计，2026-12-07 | 扫描 **500 篇网页资料**，原文含 987 行前后篇导航，清洗正文与索引中的导航残留均为 0 | 另有 5 篇真实页面完成正文、原文展开及配图视图检查；原件保留 |
| 取证链路修复，2026-12-07 | **123 项定向测试通过**；长征活动问题真实 API 返回 4 项活动及有效引用 | 修复误排除已读原文的问题；一次真实问题回归，尚未重测整体回答质量 |
| 全套离线回归，2026-12-07 | 后端 **976 passed / 106 skipped**，另有 93 个 subtests；采集器 **106 passed** | 提交前运行，包含上述取证修复；跳过项不计入通过数 |

正文清洗已完成隔离对照并保留失败结果：早期候选出现过必要证据损失，后续修复了短姓名与元数据取证问题。**修复后的证据可用性通过检查，整体 Top16 检索质量和最终回答质量仍需重新评估**，因此不把降噪或片段减少直接表述为整体准确率提升。

离线测试主要使用合成夹具与模拟模型接口；真实接口验证单列。已有题目属于回归题，不作为新盲测。通知正文、人工标注和调用明细随本机私有数据保存，不随源码公开；上述业务评测无法仅凭公开仓库完整复现。公开可运行的验证入口见 [测试说明](docs/TESTING.md)、[清洗测试](backend/tests/test_notice_cleaning.py)、[取证上下文测试](backend/tests/test_evidence_context.py) 和 [配图测试](backend/tests/personal/test_article_media_stage2.py)。

## 运行与部署

已在 **Windows + PowerShell + PostgreSQL/pgvector** 的本机环境运行，默认访问 `http://127.0.0.1:8094`。

### 1. 安装依赖并执行离线检查

需要 Python 3.11+；前端 Node.js 20.19+ 或 22.12+，完整版本要求见各模块的依赖声明。

```powershell
python -m venv backend/.venv
.\backend\.venv\Scripts\python.exe -m pip install -r backend/requirements.lock.txt
.\backend\.venv\Scripts\python.exe -m pip install setuptools==65.5.0 wheel==0.45.1 -r backend/requirements-test.txt
.\backend\.venv\Scripts\python.exe -m pip install -e backend --no-build-isolation --no-deps
npm --prefix frontend ci
npm --prefix services/portal-collector ci --ignore-scripts
.\scripts\test.ps1 -Python .\backend\.venv\Scripts\python.exe
```

统一测试命令执行后端回归、采集器测试和前端生产构建；缺少独立 PostgreSQL 测试目标的用例会明确跳过。

### 2. 配置完整运行环境

按 [安装与运行](docs/SETUP.md) 初始化 PostgreSQL/pgvector、数据库迁移、独立解析器与运行身份；从 `configs/deployment.example.json` 和 `backend/.env.example` 建立本机配置，填写服务端凭据、资料空间及授权策略。门户采集需用户在独立浏览器中手动登录。

仓库不包含个人数据库、通知原件、云凭据或门户登录态。首次克隆还需完成上述初始化，当前未提供完整的一键新机部署。

### 3. 启动已配置的服务

```powershell
.\scripts\project.ps1 -Action start
.\scripts\project.ps1 -Action status
# 浏览器访问 http://127.0.0.1:8094
.\scripts\project.ps1 -Action stop
```

默认读取 `var/config/personal.local.json`。可通过 `/api/health`、`/api/runtime`、`/api/index-status` 检查健康状态、实际模型与索引参数。真实问答、Embedding、OCR 及联网服务需要相应凭据与资料授权，并可能产生调用费用。

## 源码结构

```text
backend/src/
  main.py             产品组合与生命周期入口
  agent/              意图、图编排、原文取证、回答与校验
  api/                HTTP 接口
  conversations/      会话与上下文
  ingestion/          导入、换版、采集与清洗
  retrieval/          BM25、Dense、RRF 与索引维护
  documents/          原件、附件、媒体与 OCR
  persistence/        数据、版本与调用账本
  security/           授权与凭据边界
  integrations/       模型及外部服务适配
  parsing/            独立解析器适配
  core/               路径、版本与进程管理
backend/tests/        功能回归与合成夹具
frontend/             Vue 前端
services/
  portal-collector/   Playwright 浏览器采集器
  document-parser/   独立文档解析进程
scripts/              安装、启停、测试、备份与打包
configs/              无凭据配置模板
docs/                 架构、安装与测试说明
var/                  本机运行数据与实验记录，排除于 Git
```

## 已知限制与项目状态

- **已运行**：单用户本地服务，支持资料采集与管理、混合检索、多轮问答、附件与配图取证、正文清洗及来源回看；近期完成清洗视图一致性和原文误排除修复。
- **质量边界**：答案受资料覆盖、召回和模型选段影响，仍可能遗漏活动或必要事实；全库检索存在耗时较高的情况，尚无稳定的端到端延迟承诺。Dense 不可用时可退回 BM25，并保留降级状态。
- **身份与业务边界**：未接入学校统一身份认证、学籍数据库或正式业务系统；尚未实现多人权限管理。门户手动登录用于本人有权查看的资料采集。
- **部署边界**：尚未完成生产级公网 HTTPS 部署、运维监控及一键跨机器初始化；旧 DOC 转换依赖另行配置的 Windows/WSL Office 环境。
- **下一步**：补齐修复后的整体检索与回答回归、改进配图绑定，并完善公开示例数据及新机初始化流程。

本项目用于个人工程实践与研究，不是学校官方服务；回答以引用原文为核验依据，具体事项以学校正式通知为准。
