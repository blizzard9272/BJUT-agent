> 2026-11-03第三项：FAQ和资料停用/恢复产品功能已移除，历史数据与来源保护保留。当前工程入口为scripts/project.ps1，命令及发布版本静态校验关系见根docs/SETUP.md；以下旧阶段内容只作历史，不作为当前操作指令。

> 2026-11-03 第二项归位：当前唯一前端 `frontend`、采集器 `services/portal-collector`、解析器 `services/document-parser`、工程入口 `scripts/project.ps1`。正式源码不再加载旧 Personal 业务目录；私有安装/数据仍原地，生产未切换。新入口必须使用明确配置，不使用以下历史默认命令操作生产。详见 [第二项交付](../docs/maintenance/前端与独立服务迁移交付.md)。

> 2026-11-03：本文件旧平铺入口为历史说明。当前后端是可安装的 `src` 工程，使用显式路径配置和 `main:create_app` factory；生产未切换。命令、过渡引用和限制见 [迁移交付](../docs/maintenance/后端源码迁移交付.md)。

# 当前版本说明

V0.1.0个人内测版：P3.3内网个人版入口8094，公网P2入口8092，二者分别运行。当前启动与依赖以[安装与运行](../docs/SETUP.md)为准。以下是历史开发记录；其中“当前”、旧入口和阶段验收状态均指记录当时，不作为最新运行说明。历史work验证材料不包含在源码包中。

---

# BJUT-agent 后端 · P2

## 当前 P2 公网 RAG（2026-10-19）

根目录PowerShell运行 `.\tools\Rag.ps1 start`，唯一公网RAG入口 **http://127.0.0.1:8092**；检查／累计账本／停止用同一脚本的status／budget／stop。当前为真实PostgreSQL＋pgvector及LangGraph StateGraph、LangChain模型／工具接口；已有外部调用授权与累计记账状态保持，预算限制关闭。`/api/runtime`核对engine=langgraph-stategraph、schema=p2_0002；普通启动复用文档向量，不自动迁移／清空会话。

已完成实现、重启与备份恢复技术自检，仍待主控复核和人工内容／引用／PDF阅读顺序／视觉验收。保留原招生问句及跨资料回答限制；不接内网、Ubuntu或新FAQ，不提交推送。当前资料包含三份明确测试文件。完整命令、状态迁移、调用用量、失败及5分钟人工步骤见[P2交付](../work/P2_LangGraph/交付与验收.md)。

以下M6.1及更早内容为历史说明，不作为当前公网RAG入口。


M6.1 当前演示由最新 FastAPI 0.6.1 同源提供构建 Vue 和完整 API，入口 http://127.0.0.1:8088 。在代码根目录执行 `./tools/Demo.ps1 start`，停止用 `./tools/Demo.ps1 stop`；持久正式备份副本、身份核验、显式重置及技术证据见[统一启动说明](../README.md)和[M6.1交付](../work/M6.1/交付与验收.md)。演示入口禁止真实供应商调用且不提供模拟成功答案；普通应用的真实配置接入保持。正式库未迁移、8001／5173未重启，正式启用和人工事实／视觉验收另行安排。以下早期地址及阶段描述均为历史记录，不用作当前入口。

M2准备、接口保护及人工步骤见本文末尾“M2真实预置问答”，完整证据见[本轮验收说明](../work/M2/交付与验收.md)。

## 环境与安装

已实测Windows / PowerShell、Python 3.11.6、FastAPI 0.143.1、Uvicorn 0.54.0、SQLite（Python内置）。沿用M0.2独立环境和锁文件，M1未增加第三方依赖。

已有.venv时直接使用。首次安装：

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
```

## 导入核对过的真实资料

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
$env:PYTHONIOENCODING = 'utf-8'
.\.venv\Scripts\python.exe ingestion.py seed\official_documents.json
```

导入不发网络请求，使用2026-10-15重新核对的官方HTML正文快照。来源、核对边界见[seed说明](seed/README.md)。默认数据库固定为本目录data/bjut.sqlite3，不受服务启动工作目录影响；可用`--db <路径>`导入隔离测试库，但API始终使用默认库。

输入为UTF-8 JSON数组，每项字段为title、body、url、published_at（YYYY-MM-DD或null）。收录时间由实际首次入库生成，UTC ISO 8601；发布时间未知就传null，不以收录时间代替。内容指纹是标题、正文、URL和发布日期组成的确定性JSON的SHA-256，不含收录时间。

- 新URL：`inserted`，退出码0。
- 同URL且指纹相同：`skipped`，退出码0，不改ID、正文或收录时间。
- 同URL而正文或关键元数据不同：明确`URL conflict`，退出码2，整批回滚，不覆盖原记录。
- 无效输入／读文件错误：退出码2。URL仅接受bjut.edu.cn及其子域HTTP(S)链接；本地导入不会下载链接或执行正文。

数据库按方案建立documents、chunks、faqs、faq_sources四表，M1保留两条documents；M2写入两条faqs及两条faq_sources，chunks留空，不实施分段或检索。data目录为忽略的运行产物，重装依赖时保留它；迁移机器时另行备份数据库，或用快照重建（重建会产生新的收录时间）。

## 启动与停止

服务绑定127.0.0.1:8001，8000是其他服务，请勿停止。当前M3服务已启动；自行启动前检查端口，若占用先确认身份，不结束陌生进程。

停止本次Agent服务（核对PID、创建时间和命令行）：

```powershell
& 'D:\SoftwareProjects\BJUT-agent\work\M3\Stop-Backend.ps1'
```

自行启动：

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
.\.venv\Scripts\fastapi.exe run --host 127.0.0.1 --port 8001
```

自己启动的终端按Ctrl+C停止；上述停止脚本只认本轮服务。pyproject.toml入口main:app，无自动重载；新空库启动会初始化表，不自动导入资料。8001若被其他服务占用，选择空闲端口，并同步frontend/vite.config.js中的代理目标及验收地址。

前端另一终端启动（5173已有服务时直接复用）：

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\frontend'
npm run dev
```

Vite将/api原路径转发到8001，不去掉/api前缀，不添加健康检查页面。preview沿用Vite的server.proxy默认继承；本轮实际验证的是5173开发服务。单独打开dist/index.html不提供API，生产静态托管不属于M1。

## M1资料接口验收（继续可用）

1. 执行导入，首次新库应有两项inserted；重复执行应有两项skipped。
2. 打开[列表](http://127.0.0.1:8001/api/documents)和[同源列表](http://127.0.0.1:5173/api/documents)，应有两篇真实资料，核对标题、URL和发布日期。
3. 从返回的id打开`/api/documents/{id}`，详情增加body和file_path（当前均为null）；按url打开学校原文，核对正文、日期。列表不返回长正文；发布时间可为null、收录时间为UTC、enabled为布尔值。
4. 打开[不存在的资料](http://127.0.0.1:8001/api/documents/999999)，应返回HTTP 404及`{"detail":"Document not found"}`。
5. Ctrl+C停止自己启动的后端，然后用同一命令重启，再读列表／详情；ID、正文、指纹与首次收录时间应不变。
6. 可在[Swagger UI](http://127.0.0.1:8001/docs)执行两个documents接口；[原健康接口](http://127.0.0.1:8001/api/health)继续可用。

终端直接验收：

```powershell
curl.exe --noproxy "*" -i http://127.0.0.1:5173/api/documents
curl.exe --noproxy "*" -i http://127.0.0.1:8001/api/documents/1
curl.exe --noproxy "*" -i http://127.0.0.1:8001/api/documents/999999
```

## 自检

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m pip check
```

16项回归测试通过；M2实际HTTP、隔离失效保护、重启与浏览器检查见D盘work/M2/交付与验收.md及原始JSON；M1历史证据仍在work/M1。测试使用data目录内自动清理的隔离库。Starlette 1.8.0的TestClient对现有HTTPX依赖提示弃用，当前测试通过，M1没有为消除此提示变更依赖；实际TCP和Chromium验证另有证据。

本轮不实现管理页面、模型调用、自动采集或更新；停在M3，不继续M4，不提交或推送。


## M2真实预置问答

已有M1资料时，显式运行以下离线准备命令，不需重新导入资料：

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
$env:PYTHONIOENCODING = 'utf-8'
.\.venv\Scripts\python.exe faqs.py seed\official_faqs.json
```

首次两项inserted；重复两项skipped且ID、复核时间不变。来源必须与种子固定的复核指纹相符、处于启用状态、摘录为正文中的连续文字。任一不符退出2，整批回滚；已有问题的答案／绑定被改或进入待复核时，也拒绝覆盖或重新批准。可用--db指定隔离库，但服务仍固定读取backend/data/bjut.sqlite3。命令不改M1正文，不会下载未解析附件。

两条问答：2027年招生章程入口与非全日制报考对象；2027研考1105报考点的报名时间与已预报名条件。答案依据M1正文核对，reviewed表示本轮Codex逐项核对，不表示用户已完成人工内容验收。复核时间为命令首次执行的UTC时间。

- GET /api/faqs：仅返回当前可用条目，包含id、question、answer、review_status、reviewed_at、available:true及sources。
- GET /api/faqs/{id}：同一详情；无该ID为404；有记录但待复核／缺少有效来源为409，detail包含code=faq_unavailable和中文提示，不含答案。
- sources包含资料id、title、url、published_at（可空）、collected_at、excerpt和reviewed_fingerprint。
- 每次读取在同一SQLite读事务中核对全部绑定来源；任何来源缺失、停用、指纹变化、实际正文与存储指纹不符或摘录失效，整条答案都不可用。缺少复核时间也不可用。当前只支持本轮官方网页来源。

Vue首页读取5173同源/api/faqs；点击后再次读取详情。引用打开前重新核查详情，失败清除缓存答案和来源；没有实时推送，已经打开的历史内容在下一次读取时核查。M3已接通自由提问本地检索；完整输入现有标准问题仍精确匹配FAQ，不走检索或模型。

人工验收：首页点击两条问题之一→查看答案中年度和对象条件→点击[1]→核对摘录／发布日期／收录与复核时间→打开官方原文→关闭按钮或Escape返回并保留草稿。768–1279宽度用现有“常见问题”按钮展开选择面板，Escape收起；手机问题在首页下方。创建新对话返回问题列表。用Ctrl+C停止自己启动的后端并重启，检查问答与来源绑定仍在。

地址：[问答列表](http://127.0.0.1:5173/api/faqs)、[答案1](http://127.0.0.1:8001/api/faqs/1)、[首页](http://127.0.0.1:5173/)、[来源预览](http://127.0.0.1:5173/?preview=source&faq=2)。新终端直接运行原启动命令即可；端口已有本轮服务时先用work/M2/Stop-Backend.ps1停止。自己启动用Ctrl+C。

真实TCP失效保护可在项目根目录执行`.\backend\.venv\Scripts\python.exe .\work\M2\verify_guards_http.py`，仅操作work/M2隔离副本，使用系统分配空闲端口并自动停止，不修改正式库。


## M3本地检索：安装、准备和运行

当前环境新增jieba 0.42.1、rank-bm25 0.2.2及其NumPy 2.4.6依赖，全部固定在requirements.lock.txt。已有环境更新及准备：

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
$env:PYTHONIOENCODING = 'utf-8'
.\.venv\Scripts\python.exe retrieval.py rebuild
```

默认库仍为backend/data/bjut.sqlite3。命令不改documents、faqs、faq_sources；当前两篇资料得到175个段落片段。可用--db指定隔离库。新空库需先按M1导入资料、按M2准备FAQ，再建索引；不要覆盖已有data。

原chunks表增加document_fingerprint、tokens_json、context；新增单行retrieval_state内部元数据表，保存版本、来源指纹清单、片段校验值、构建状态与时间。按原正文空行计段（标题也计数），纯标题不单独检索；相邻条件引导句与圈号条目合块，保存起止段。所属上文按原文另存／展示，不生成或拼写新的适用条件。纯图片占位和附件链接不入检索，未解析附件不算正文事实。

采用jieba精确分词（HMM=False）、少量停用词和rank-bm25的BM25Plus排序；语料与问题使用相同处理。按词面覆盖、年度及明确对象条件筛选，最多5个；不足时少返或无结果，不补齐数量。标题提取的招生年度与published_at分开；“2026年网上报名时间”可匹配2027研考的2026报名正文，“2026年硕士招生条件”不能凭2026发布日期匹配2027资料。“今年”等相对年度要求明确。

每次检索读取同一SQLite快照，排除停用／已删除资料，检查有效资料正文指纹及索引清单、片段校验。资料内容变化、重新启用却未入索引、未准备／构建中／失败／索引损坏时返回503和index_unavailable，不使用失效旧片段。重建先标building，片段与ready状态事务提交；写片段失败回滚并标failed，CLI退出2，修复后重新运行命令。FAQ不依赖检索索引，索引失败仍可读取有效标准答案。

无自动重建、自动采集、语义改写或模型生成。未知词采取保守无结果，因此同义表达可能漏检；词面匹配不是完整语义判断，片段及上文可能只提供相关指引，必须打开原文核对，不能当作完整答案。

后端当前已运行。需要自行重启时先停止已验证的本轮服务，然后启动：

```powershell
& 'D:\SoftwareProjects\BJUT-agent\work\M3\Stop-Backend.ps1'
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
.\.venv\Scripts\fastapi.exe run --host 127.0.0.1 --port 8001
```

自己启动的服务Ctrl+C停止。脚本只认本轮记录身份；8000其他服务不操作。服务重启不自动重建，已准备的分块／状态从SQLite恢复，分词缓存也在D盘backend/data。

接口：POST /api/search，JSON为`{"query":"1105报考点网上报名时间","limit":5}`，query为1–1000个非空白字符，limit为1–5。200返回kind=retrieval、status=ok或no_results、query、message、indexed_at及hits；无结果hits为空。每个hit包含chunk_id、document_id、excerpt、context、locator、title、url、published_at、collected_at、admission_year、content_fingerprint和排序score。score不是可信度或答案。无效输入422，索引不可用503。

```powershell
$body = [System.Text.Encoding]::UTF8.GetBytes('{"query":"1105报考点网上报名时间","limit":3}')
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:5173/api/search' -ContentType 'application/json; charset=utf-8' -Body $body
```

浏览器打开[首页](http://127.0.0.1:5173/)直接输入问题，或[Swagger](http://127.0.0.1:8001/docs)执行POST接口。真实测试问题／命中、保护与重启证据及人工步骤见[本轮交付](../work/M3/交付与验收.md)、[实际命中结果](../work/M3/测试问题与实际命中.md)。回归命令仍在backend执行unittest discover -s tests -v（25项通过）；既有TestClient弃用提示保留，真实TCP与浏览器验证单列。

技术依据：[jieba作者文档](https://github.com/fxsjy/jieba)、[rank-bm25作者文档](https://github.com/dorianbrown/rank_bm25)。本轮未加向量库、模型或管理页，停在M3等待用户验收。



## M4依据生成：配置、运行和验收（2026-10-16）

M4是普通JSON问答：自由问题→本地检索→一次百炼整理→编号／格式／来源校验→Vue回答及原文。无依据不调用；索引异常503不调用；M2预置FAQ不调用。查看来源只POST /api/search，不重复生成。模型失败时保留仍有效的检索依据；来源失效清除失效回答及片段，不回退样例。

### 环境与密钥

新增独立llm_client.py／qa.py，HTTPX0.28.1和python-dotenv1.2.4已在原完整锁中，本轮将其声明为直接依赖；没有新增SDK／Agent框架或升级包。Python3.11.6、FastAPI0.143.1、Vue3.5.44和Vite8.3.4沿用。

当前用户选择`qwen3.7-flash-2026-07-15`，空配置模板已更新；客户端同时兼容历史`qwen-flash-2025-07-28`（代码未配置型号时仍用旧默认），北京`cn-beijing`，非思考JSON输出。新快照能力见[官方文档](https://help.aliyun.com/zh/model-studio/qwen3-7-flash)，本轮5次真实调用通过；以下价格仅为旧型号历史核对，不能套用新型号。2026-10-16核对[官方模型与价格](https://help.aliyun.com/zh/model-studio/qwen-flash)、[兼容接口及地域](https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope)、[JSON输出](https://help.aliyun.com/zh/model-studio/qwen-structured-output)：北京短上下文≤128K输入0.15元／百万Token、输出1.5元／百万Token；免费额度、优惠及实际账单以用户控制台为准。

只接受以下北京Base URL（不含/chat/completions）：

- `https://dashscope.aliyuncs.com/compatible-mode/v1`：官方仍支持的原端点，本轮使用默认配置成功调用。
- `https://{WorkspaceId}.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`：官方推荐的业务空间端点，替换为自己北京空间ID；本轮未调用此种端点。

API Key必须来自同一北京地域。客户端拒绝其他地域、非白名单端点及不在当前支持集合内的模型，避免静默变更费用或发送密钥到其他地址。业务空间端点权限仍由用户账户决定。

用户在本地编辑backend/.env，不把真实Key发到聊天。进程环境变量优先于.env，环境已配置时无需复制文件。本轮检测到后端进程环境配置并完成真实调用，未创建／改写真实密钥文件，也未输出Key。

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
# 只在.env不存在时创建模板；已有配置不要覆盖。
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item -LiteralPath '.env.example' -Destination '.env' }
notepad .env
```

填写DASHSCOPE_API_KEY（仅本地）、BJUT_MODEL、BJUT_MODEL_REGION、BJUT_MODEL_BASE_URL；后三项模板已给默认值。.env及.env.*被忽略，仅空值.env.example可纳入源码。不能使用VITE_*存Key、打印.env或把它复制到work。应用按请求读取本地配置；如果修改的是启动终端环境，须在相应环境重启服务。

### 准备与启动

```powershell
Set-Location -LiteralPath 'D:\SoftwareProjects\BJUT-agent\backend'
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
$env:PYTHONIOENCODING = 'utf-8'
# 当前M1／M2资料及175段索引已在，不需要重导或重建。
# 仅首次准备／资料更新／索引明确要求重建时：
.\.venv\Scripts\python.exe retrieval.py rebuild
.\.venv\Scripts\fastapi.exe run --host 127.0.0.1 --port 8001
```

前端在`D:\SoftwareProjects\BJUT-agent\frontend`执行`npm run dev`，绑定127.0.0.1:5173。此前服务状态为当时快照，本轮独立验收临时服务已停止，请先按命令启动；端口占用不要停止其他服务。若要重启本轮服务，先核对并执行`& 'D:\SoftwareProjects\BJUT-agent\work\M4\Stop-Services.ps1' -Service backend`；自己的前台终端用Ctrl+C停止。前端需停止时脚本指定-Service frontend，两者都停止指定-Service all；脚本按PID、创建时间、命令行核对，身份变化不操作。历史M3停止脚本已不代表当前进程。

### 接口与保护

`POST /api/ask`，JSON `{"query":"请问1105报考点具体什么时候报名？"}`；query非空、最多1000字符。直连8001与5173同源代理都可用，地址栏GET会405，使用首页或/docs执行POST。

200正文kind=qa，status为ok／no_results／insufficient／error。paragraphs每段含text、source_ids、scope_contexts；sources的citation_id只由后端按本次依据编排，附真实URL、日期、定位、摘录、原上文和指纹。scope_contexts由后端从被引用来源抽取并在答案旁展示，防止模型省略招生单位及排除条件。返回retrieval保留M3依据；model_called／model／usage仅为本次请求元数据，不能将模拟测试元数据当真实调用凭证。error_code为可公开的受控错误类别，不转发供应商错误原文、请求头或密钥。

无依据200/no_results，不调用回答模型；启用Embedding时检索可能已产生向量请求；模型无法支持细节insufficient；未配置／供应商异常／超时／引用错误200/error（无成功答案）；索引未就绪／变化／失败503/index_unavailable；非法输入422。无引用、有越界编号、模型夹带URL／引用符号、截断输出、明显遗漏1105材料缴费范围等拒绝成功。生成后重读当前片段及来源身份，停用／内容／定位／上文变化则作废；前端再次打开来源也重核，不重复调用回答模型；成功查询向量复用缓存。

仅使用完整片段及原上文，上下文最多24000字符，输出最多1500 Token；不截断条件去拼提示。关闭联网搜索、思考和流式；不自动重试。HTTPX连接5秒、读25秒、写10秒、连接池5秒，前端等待45秒；读超时是网络阶段超时，并非全调用硬截止。取消等待／切换问题不能保证供应商停止或不计费；序号与AbortController阻止迟到结果覆盖。

### 核对与边界

- 三条口语：我想知道2027年非全日制研究生的报考条件是什么？／请问1105报考点具体什么时候报名？／2027年硕士研究生报名时间是几点到几点。
- 先核对招生年度2027与报名日历年2026，再核对对象和原上文；非应届户籍／社保要求仅在相应招生单位及排除条件下适用。片段条件不等于全部报考资格。
- 再试图书馆、2028招生年度、1106报考点等未覆盖问题，确认不编造；创建新对话点击标准FAQ，确认仍是独立标准答案。
- 选择引用→来源→打开官方原文；关闭或Escape保留草稿、焦点；手机来源为全屏，长上文需滚动。

[本轮交付与验收](../work/M4/交付与验收.md)、[实际问题与回答](../work/M4/实际问题与回答.md)、[修改清单](../work/M4/修改清单.md)。真实调用与模拟／故障注入分别存档。引用有效与上文展示不等于语义自动核实，重要条件仍由用户核对；未知主题、复杂同义或否定表达可能保守返回无结果。本轮不解析附件，不联网补查，不做资料管理、模型质量承诺或生产部署。M4自检后等待用户验收，不继续M5，不提交／推送。

## 2026-10-16：M4独立验收与下一步交接

M4独立技术验收通过；用户新选 qwen3.7-flash-2026-07-15 已补齐白名单兼容，保留旧快照。40项回归、21题真实检索、隔离TCP／四视口模拟与FAQ回归、构建及pip check通过；新型号5次真实调用成功，共4419 Token，桌面／手机引用及官网摘录与上文核对通过。故障注入与真实调用分别记录，引用有效不等于完整事实保证。用户.env及正式库不变，临时服务停止；未替用户声称内容／视觉人工验收完成。

本轮按用户要求交接M5.1真实资料列表、搜索／来源状态筛选及只读详情；不实施M5.1，不自动进入后续增量，不提交推送。完整结果见D:/SoftwareProjects/BJUT-agent/work/M4/review_20261016/验收结论.md。


本轮证据与截图：[独立验收](../work/M4/review_20261016/验收结论.md)。若进程环境已设置API配置，它仍优先于.env；不要打印密钥或覆盖已有文件。


## 2026-10-16：M5.1实现与自检完成，待人工验收

本轮后端应用代码、依赖、正式库及.env不变；Vue复用原GET /api/documents完整列表和GET /api/documents/{id}，未增加服务端筛选参数或写操作。浏览资料只GET，不调用模型。40项回归、25次实际HTTP及隔离库进程重启通过；正常服务已重启为main:app并保留供验收，正式库列表／正文一致。

启动仍在本目录执行 `.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001`，无需重导／重建。当前PID身份及安全停止脚本见work/M5.1/services.json、Stop-Services.ps1；旧M4服务脚本不适用于当前进程。完整结果：[M5.1交付与验收](D:/SoftwareProjects/BJUT-agent/work/M5.1/交付与验收.md)。技术自检完成，用户人工验收待确认，不继续M5.2。

## M5.1独立验收更新

用户人工验收及独立复验通过，40项回归、六视口及故障／导航、HTTP／重启、构建通过；供应商0调用，原服务保留。下一步仅交接M5.2，尚未开发。完整记录：[独立验收](D:/SoftwareProjects/BJUT-agent/work/M5.1/review_20261016/验收结论.md)。


## 2026-10-16：M5.2实现与技术自检完成，待人工验收

M5.2已实现“官网链接→安全读取→只读预览→确认同份正文入库→索引→列表／详情／原文及本地检索”。HTTPX＋Beautiful Soup，限定bjut.edu.cn公开HTTP(S)，每次跳转校验、公网IP固定及TLS原域名核对、单篇低频／大小／超时限制；取消不写资料，重复及冲突不覆盖，索引失败区分已保存与可检索并可恢复。保留当前frontend基线，无上传／更新／自动发现／额外模型调用。

技术自检：60项回归、pip check、23模块构建、31次隔离TCP／进程重启、四视口真实导入闭环、桌面手机10项导入错误恢复、M5.1六视口及12项故障回归、正常服务重启后列表／正文／检索／FAQ一致均通过。正式仅新增图书馆2023年春季历史开馆通知（2023-02-07，ID3，1902字符），资料2→3，片段175→191；原资料／FAQ／来源绑定及175旧片段逐字段保留，.env不变，供应商调用0。样本是历史通知，不代表当前开馆安排。

当前正常main:app与Vite保留，入口 http://127.0.0.1:5173/#materials/import ；代码、工具、隔离库、日志与截图仅D盘。完整改动、读取边界、局限、证据与人工步骤见[M5.2交付与验收](D:/SoftwareProjects/BJUT-agent/work/M5.2/交付与验收.md)。实现和技术自检完成，不替用户声称人工内容／视觉验收完成；停在M5.2，不继续M5.3，不提交推送。前文仅交接M5.2为历史状态。

本轮需安装完整requirements.lock.txt（新增Beautiful Soup／SoupSieve，未升级已有包）。正常启动命令不变；官网导入API和安全／限制说明见D盘work/M5.2/交付与验收.md。当前正式库三篇、191片段ready，无需重导。索引失败恢复命令 ` .\.venv\Scripts\python.exe retrieval.py rebuild `，不会重新读取官网；导入时预览／取消不写documents，确认采用后端快照，重复／冲突不覆盖。

当前正常服务8001保留，停止仅用work/M5.2/Stop-Services.ps1核对身份，旧批次PID不适用。用户本地.env不覆盖或输出。60项回归及实际HTTP／浏览器通过，仍待人工验收，不继续M5.3。



## 2026-10-16：M5.2学校简介漏段修复完成，待人工验收

修正多区域正文、主区标题和有限完整性保护，新增9项回归，全部69项通过。学校简介ID4按核对预览定向补齐为2049字符，4篇208片段ready，其他资料、FAQ、.env保持；重复URL仍拒绝覆盖，无通用更新接口。启动命令不变，正常服务已重启，身份work/M5.2/services.json已更新。[修复交付与验收](D:/SoftwareProjects/BJUT-agent/work/M5.2/content-fix_20261016/修复交付与验收.md)含限制与人工步骤，不需重新导入。

## 2026-10-16：M5.2独立技术验收通过，交接M5.3

本轮核验包含学校简介漏段修复后的4篇／208片段基线。70项回归、pip check、23模块构建、31次隔离TCP／重启、桌面手机导入、10项导入错误恢复、六视口资料流程及11项故障回归通过；学校简介新鲜读取16段／37个可见文字节点覆盖且与现有收录相同。模拟回答下4组新来源展示及副本重启前后各14次HTTP检查通过，供应商调用0。

修正来源面板固定研究生招生网标签、qa提示词固定2027招生／1105范围，保留原1105材料缴费保护。正式库及.env不变；后端按身份重启加载修正，正常监听PID87588，原前端PID93068保留，当前身份在D盘work/M5.2/services.json。停止脚本另修正PowerShell5.1数组展开与空选择保护，夹具验证5.1／7兼容。用户逐项内容及视觉验收未代为确认。

下一阶段只交接M5.3 TXT／Markdown上传、原件保存下载及文件检索／来源；本轮未实施M5.3，不进入M5.4，不提交／推送。完整证据与简短提示词在D盘work/M5.2/review_20261016/验收结论.md和M5.3_开发提示词.md；原待技术验收状态为历史。


[本轮独立验收](D:/SoftwareProjects/BJUT-agent/work/M5.2/review_20261016/验收结论.md)。


## 2026-10-16：M5.3文本上传实现与技术自检完成，待人工验收

TXT／Markdown上传、纯文本预览、确认保存原件与正文、检索／文件引用／受控ID下载已实现。86项回归、14项来源断言、构建、真实HTTP／隔离和正式浏览器及重启通过，供应商0调用。正式原4篇与208旧片段、FAQ、.env保留，仅新增ID5／6两份技术验收文件，当前6篇215片段ready。正常8001／5173保留，当前服务身份work/M5.3/services.json；[M5.3交付与验收](D:/SoftwareProjects/BJUT-agent/work/M5.3/交付与验收.md)。待人工验收，停在M5.3，不提交推送。

## 2026-10-16：M5.3独立技术验收通过，交接M5.4

86项后端回归、14项前端来源断言、构建、真实TCP／隔离重启、桌面手机两格式上传和8次原生下载通过；正式数据、原件、.env和正常服务保持，未改业务代码。供应商0调用，引用使用模拟模型。详见[独立验收结论](../work/M5.3/review_20261016/验收结论.md)及[M5.4任务](../work/M5.3/review_20261016/M5.4_开发提示词.md)。用户人工内容／视觉待确认，不自动实施下一阶段。


## 2026-10-16：M5.4 PDF实现与技术自检完成，待人工验收

文字型PDF逐页预览、确认同份原件／正文、检索与物理页码引用、受控对应页查看和全文下载已实现。102项后端回归、31项前端来源断言、25模块构建、56次隔离TCP、桌面／手机PDF及文本回归、六视口资料／FAQ和11类故障、正常重启前后各14次HTTP通过，供应商0调用。正式仍6篇／215片段／2条FAQ，旧字段、片段、回执、索引状态与原件逐字段／逐字节保持；未改.env。当前8001／5173，身份与停止脚本work/M5.4；[完整修改、证据与人工步骤](D:/SoftwareProjects/BJUT-agent/work/M5.4/交付与验收.md)。待用户逐页内容／阅读顺序／视觉验收，停在M5.4，不进入M5.5，不提交推送。

运行前同步 requirements.lock.txt（新增pypdf==6.20.1，不升级旧包）。PDF上限5MiB／50页／十万字，单页内容流2MiB，解析20秒；拒绝加密、损坏和无文字文件。SQLite启动仅增加可空pages_json，旧索引无需重建。GET /api/documents/{id}/pages/{physical_page}返回该物理页的单页PDF；/original返回完整原始字节。查看器1/1指单页视图，实际页号见资料定位及原页内容。索引失败仍可重试，无需重传。TXT／MD规则保持。

回归在backend执行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`；新增PDF夹具随backend/tests/fixtures/pdf保留，无需安装测试生成工具。

## 2026-10-16：M5.4独立技术验收与检索增强安排

102项回归、31项来源断言、构建、真实HTTP／隔离重启、桌面手机PDF与文本及原生下载通过，供应商0调用；正式资料、原件和.env保持。完整证据、检索补测与下一任务见[独立验收结论](../work/M5.4/review_20261016/验收结论.md)。以上为M5.4历史记录；当前M5.4R混合检索与费用边界见本文末尾。

## 2026-10-16：M5.4R实现、真实对比与验收交付

M5.4R已实现BM25＋百炼text-embedding-v4／1024维混合检索，SQLite内容／来源／模型／维度绑定缓存、查询复用、导入／重建及明确BM25降级；来源／原件／PDF物理页与FAQ保护保持。124项后端回归、pip check、25模块构建、31项来源断言、隔离TCP／故障／重启、六视口既有流程及桌面手机检查通过。

用户本轮明确授权后，使用backend/.env本地凭据，仅对隔离7篇／218片段和31题发出50次Embedding请求（文档22＋查询28），20315 Token，官方原价估算0.0101575元，未查实际账单；回答模型调用0。首轮口语10/12、PDF3/4，保留失败与高相似无关记录；用缓存调校过滤后口语12/12、关键词7/7、保护8/8、PDF4/4，原6题不退化，后续0次请求。这是同一小样本上的诊断／调校，非独立测试或通用准确率。

正式6篇／215片段／2条FAQ、原件、.env及原8001／5173服务保持。增强验收预览独立地址见D盘work/M5.4R/交付与验收.md：真实向量缓存检索＋明确模拟整理，31题外未缓存问题降级BM25，禁止新增供应商请求。新增代码／工具／证据仅D盘，F盘仅必要Markdown。待用户人工内容／引用／视觉验收，停在M5.4R，不进入M5.5、不提交／推送；此前M5.4R未实施为历史状态。

[本轮完整配置、代价和验收步骤](../work/M5.4R/交付与验收.md)。Embedding单独配置见backend/.env.example，默认false，不自动改已有.env。

## 2026-10-17：M5.4R独立技术验收通过，交接M5.5

124项回归、31项来源断言、构建及缓存／故障／浏览器复验通过，新增供应商调用0。正式资料与.env保持，启动时未有8001／5173服务；预览及停止方式见[独立结论](../work/M5.4R/review_20261017/验收结论.md)。不以缓存模拟回答代表正式启用。
# M5.5 官网资料更新（2026-10-17）

单篇网页详情提供检查→不可编辑变化预览→确认同份快照→新检索依据与关联FAQ待复核。正式原6篇／215片段／2条FAQ、原件和.env保持，仅增两张空的更新流程表。当前技术自检通过，人工内容／视觉待用户验收；完整运行身份、地址、API、恢复与证据见[交付说明](../work/M5.5/交付与验收.md)。

`/api/document-updates/documents/{id}`读取本地更新状态，`POST .../{id}/check`读取官网；`POST /api/document-updates/previews/{id}/confirm`确认，DELETE取消，`POST /api/document-updates/documents/{id}/retry-index`恢复索引。首次收录不改；检查时间与成功更新时间分别保存。旧指纹／revision／FAQ影响清单校验，持久化回执跨重启幂等；未确认预览十五分钟有效。正文、FAQ pending和旧索引失效在同一事务内提交。

BM25失败检索503，恢复不重新抓取／保存；仅语义失败返回有效BM25并明确降级，语义恢复不重建有效BM25。新增25项更新保护回归，全量149项通过。当前正式服务进程显式关闭Embedding，已有.env不覆盖；自然语言问答仍沿用本地回答模型配置，本轮未调用。旧M5.4R缓存模拟入口与M5.5隔离回放入口分开，勿用旧进程验收新更新接口。

## M5.6 文件新版本（2026-10-17）

已启用的文件详情提供“上传新版本”，TXT／Markdown／文字型PDF可互换，保留资料ID与首次收录；普通同名上传仍新增。预览包括前后正文／物理页、文件名／格式／关键变化和FAQ影响；取消或未确认不改当前原件、正文、索引、FAQ。相同原件与关键元数据无需更新。

`GET /api/file-updates/documents/{id}`读取预览／成功时间／索引回执；`POST .../{id}/preview?filename=...&title=...`接收有界原始文件字节；`POST /api/file-updates/previews/{key}/confirm`确认，DELETE取消；`POST /api/file-updates/documents/{id}/retry-index`只恢复索引。限额与原上传相同。API新增可注入file_update_service，测试不使用正式库。

新增file_update_state／file_update_previews在加载新版后端时创建，不改旧指纹算法。预览原件暂存SQLite BLOB，最多20份、十五分钟有效，过期在下次预览时清理；确认后释放BLOB，回执跨重启保留。生成名独占写新原件后，在事务内切换文件字段／正文／PDF页快照／指纹及成功时间，并令关联FAQ待复核、旧片段／向量失效。旧原件不自动删除；无历史版本页。旧指纹、实际旧原件、revision及FAQ影响冲突均拒绝覆盖；PDF换文本清除pages_json。保存失败只清理本次未登记的新原件；进程被硬杀发生在写文件后、登记前可能遗留孤立文件，当前没有自动清扫。

BM25失败暂停检索且可重试，语义失败明确降级；重试不重存原件、不变成功时间、不批准FAQ。171项全量回归通过。本轮所有写入／故障均在隔离库，正式后端保持原进程，正式SQLite没有执行新增表迁移；使用[独立验收入口与样本](../work/M5.6/交付与验收.md)体验新版。正式库、原件与.env保持，真实供应商调用0。



## M5.8 标准问答维护（2026-10-18）

`GET/POST /api/faq-management`列表／新建，`GET/PUT /api/faq-management/{id}`读取／编辑；`GET /api/faq-management/sources/{id}`取得已启用且原件有效的收录原文及版本；`POST /api/faq-management/{id}/review-preview`生成同份完整复核预览，`POST /api/faq-management/previews/{key}/confirm`启用，DELETE取消。保存只接受request_id、expected_version、question、answer和来源ID／摘录／页／预期版本，不接受URL或磁盘路径。公开FAQ继续独立无模型，待复核／失效409无答案。

新增四张流程表与FAQ版本触发器在启动新版时创建；本轮仅隔离初始化，正式8001仍0.5.5，禁止为验收重启或迁移正式库。完整限额、错误／重试、事实边界和当前隔离入口见[交付说明](../work/M5.8/交付与验收.md)。最终220项后端、50项来源校验、31模块构建及隔离业务／浏览器回归通过，供应商0；人工验收待用户，不进入M6。


## 2026-10-19：P1 PostgreSQL＋pgvector实施与技术自检完成

当前RAG演示在项目根目录执行 `.\tools\Rag.ps1 start`，同源 http://127.0.0.1:8092 。当前知识库／向量／累计账本是独立PostgreSQL＋pgvector；backend/data正式SQLite仍保留，不是当前RAG写入源。依赖按requirements.lock.txt；既有.env保持，不复制覆盖。更多启动、停止、备份恢复、ID9测试材料、已知原问句失败见 [P1完整交付](D:/SoftwareProjects/BJUT-agent/work/P1_PostgreSQL/交付与验收.md)。

## P3.1 模拟通知空间（2026-10-19）

P3.1 使用独立 PostgreSQL 数据库和 uploads，由服务端固定绑定 `public`／`internal_simulated`；只录入明确合成通知。模拟空间默认拒绝规划、生成、整理、文档／查询 Embedding、Firecrawl、直接网页读取及外部追踪，不受旧文件外发授权放宽。获准内网模型未配置，返回生成阻止，不提供 Mock 成功答案。

根目录 `tools/P3.ps1 start/status/budget/stop` 管理独立8093；backup必须先停止自有模拟服务，restore只允许新目标。当前原公网8092实例与数据保持，未默认切换或升级。P3结构必须用`tools/p3_database.py`显式升级并初始化，普通启动不迁移、不重嵌入。

完整固定路径、恢复、阻断计数、修改范围及5分钟清单见 [P3.1交付](../work/P3_Intranet/交付与验收.md)。这不是学校SSO、多用户权限或真实内网问答的验收；不自动继续真实采集。
