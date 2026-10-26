# 个人版：本地混合检索与全文问答

> 历史说明：本方案人工变式验收未通过，随后以BM25修复正文概览。2026-10-26已按用户要求把已有本地向量接回最新正文生成链路，当前为BM25＋向量文档融合，CPU重排未启用。当前配置见[p33-grounded-qa.md](p33-grounded-qa.md)。以下保留旧实现与失败边界。

2026-10-24实施；用户内容与界面验收待完成。本说明不包含私有正文、凭据或登录态。

## 当前链路

中文BM25Plus与Qwen3-Embedding-0.6B分别召回20个候选，RRF融合、按文档限制重复窗口，再由本地Qwen3-Reranker-0.6B评分（当前CPU最多16候选）。选取最多5篇相关文档，每次关联读取当前完整正文；较长内容按章节/物理页分片并有界分批阅读，再生成附原文引用的回答。

原文、原件、旧段落和引用ID保留。新的连续段落检索单元与1024维向量使用独立namespace及内容缓存，存入个人域PostgreSQL/pgvector。不能与原百炼向量混用。

“全文已读取”指入选文档的阅读范围，不等于整个主题资料全集。超出最多10批、总300秒或15次本地回答模型调用时明确失败/限制，不能截取开头后声称完整。

## 模型与运行

- Embedding：本机Ollama `qwen3-embedding:0.6b`，固定digest，1024维，关闭静默截断。
- Reranker：Qwen对应GGUF Q8_0权重，ggml-org提供的量化产物。本机Ollama将该产物识别为embedding，因此通过独立llama.cpp `/reranking`接口执行真正相关性评分。
- CPU重排序服务：WSL `bjut-p33-reranker`，仅监听127.0.0.1:18107，systemd拒绝非回环出口。P33启动核验并启动自己的服务；P33停止时按自有unit与路径身份停止它，保留共享PG/Ollama。
- 回答：原本地4B模型；个人版实际请求使用8192上下文、1800最大输出，严格JSON结构与本批引用枚举。历史p32_model_route记录保持原基线，个人版新增策略以`/api/runtime.retrieval_pipeline`及实际请求参数为准。
- GPU总显存6GB；Embedding和回答仍由原单模型Ollama轮换加载，重排序使用CPU。没有启用云端Embedding/重排序/回答。

在代码根目录用原命令操作：

```powershell
.\work\P3_Intranet\Personal\tools\P33.ps1 start
.\work\P3_Intranet\Personal\tools\P33.ps1 status
.\work\P3_Intranet\Personal\tools\P33.ps1 stop
```

沿用原55432数据库目标和11435本地Ollama；数据库/模型未运行时先按个人版原启动速查恢复，不改连5432，不重置资料。

新机器准备公开权重与CPU运行时（需要先有原本地Ollama与WSL Ubuntu，且已有个人目标配置）：

```powershell
.\backend\.venv\Scripts\python.exe .\work\P3_Intranet\Personal\app\setup_retrieval_models.py
```

下载仅涉及公开模型/官方运行时，约1.3GB；不发送知识库内容。运行期不自动下载。权重、运行时、回执、缓存及真实问答均在忽略目录中，源码包不包含它们。

## 验证边界

本轮完成后端回归、定向检查、构建、真实本地原问题闭环、前端数据契约与完成请求零新增推理重放。没有运行Playwright验收脚本，没有替代用户内容/引用/界面验收。

CPU重排序及多批本地阅读有明显延迟；当前同题成功工程复核约76秒。初次无缓存、不同问法和长文可能更慢，不作为延迟保证。原问题工程复核不是独立准确率评估。

版本校验与引用结构检查不证明全部句子的语义正确。用户验收还应检查日期、对象、限定条件、主要信息覆盖与无依据内容。技术失败保留，不清账本或用Mock成功答案替代。

详细本机证据与失败记录位于`work/P3_Intranet/Personal/hybrid_20261024/`，其中答案仅在本机保存，不应纳入Git或发到外部服务。
