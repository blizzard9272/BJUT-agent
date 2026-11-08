# 后端工程

第三阶段源码检查点 `stage3-20261108`，产品及安装包版本 `0.1.0`。
后端使用 FastAPI、LangGraph/LangChain、PostgreSQL/pgvector，源码唯一入口为 `src/main.py`。

## 功能

- 云端问答、关键词与语义检索、持久会话和来源重放。
- 官网自主搜索、正文读取、长文及复合事项选段、区间与指纹引用校验。
- 资料上传/换版、通知与附件关联、独立解析和既有门户增量流程。
- 模型、Embedding、官网和门户出口分别控制，调用和费用记账；私有资料不因联网开关开启而自动获准外发。

## 安装与运行

从代码根目录通过 `scripts/project.ps1` 的 `setup`、`start`、`status`、`stop` 操作。
安装先构建非editable wheel；Python、Node、PostgreSQL与解析依赖按锁文件及显式本机配置提供。
具体步骤见 [安装说明](../docs/SETUP.md)，配置模板为 `configs/deployment.example.json`。
实际环境文件、数据库描述、凭据、服务策略、原件与浏览器状态放在被忽略的本机 `var` 目录。
复制 `.env.example` 后只在本机填入密钥；云模型及官网日常额度需分别配置和授权。

## 维护

- 数据库迁移位于 `migrations`，包括日常联网账本和云授权迁移。
- 授权管理、联网配置、升级及备份恢复入口见 [运维说明](../scripts/ops/README.md)。
- 根 `VERSION` 与 `pyproject.toml` 保持一致；使用 `scripts/release/package_backend.py` 检查及打包。
- 源码发布不附带测试、验收程序、模拟供应商、运行环境、真实数据或构建产物。

本检查点不自动执行迁移、采集、索引、外部调用或服务切换。门户真实采集保持当前暂缓边界。
