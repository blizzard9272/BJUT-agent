# 当前工程安装与运行

代码根 `D:/SoftwareProjects/BJUT-agent`；F盘只保存管理文档。当前唯一产品使用根frontend与可安装backend/src；不从旧Personal/P/M源码启动。

## 当前机器日常入口（2026-11-04）

代码根目录执行 `.\scripts\project.ps1 -Action start/status/stop`（将斜杠分隔的动作替换为一个动作）。默认读取 `var/config/personal.local.json`，实际页面 http://127.0.0.1:8094 。也可通过 `-Config <明确的.local.json>`选择配置。配置不在源码包内，缺失时拒绝；不会初始化空目标来替代原资料。

本机后端安装 `var/envs/backend-0.1.0-20261104`，状态 `var/state/personal`，前端冻结产物 `var/releases/0.1.0-20261104/frontend-dist`，独立解析安装 `var/tools/document-parser`，PG工具 `var/tools/postgresql`／新集群 `var/infra/postgresql/runtime/cluster`（55433），原模型权重校验复制至 `var/models/ollama`（Windows Ollama 11435，NO_CLOUD=1）。基础Python、Node、Edge和Ollama可执行文件为当前机器现有外部安装。运行配置、当前描述、凭据和身份均显式绑定新路径；不要从历史工具的默认值选择目标。

start通过 `scripts/ops/local_services.py`核对集群系统标识、路径和进程归属，并验证既有模型摘要，再启动应用；已有不明监听直接拒绝。stop只正常停止已核验应用／采集器，不停止PG或模型。应用日志在 `var/state/personal/runtime/server.log`。基础设施退出／升级需要另行核验，不按端口杀进程。

DOC显式配置 `BJUT_DOC_WSL_DISTRIBUTION=BJUT-DOC-Stage1-20261104`，仅该独立guest用于unshare断网Office；关闭systemd/interop自启，默认发行版保持。当前补验结束后已停止该guest，下次DOC请求会只启动指定guest。`parser-check`仅核对解释器依赖，不能替代实际转换证据。具体合成原件摘要、段落／单元格与超时记录见正式迁移交付。

维护备份必须先退出全部相关写入者再运行backup，并补全private/profile/许可/水位/回执/运行配置；asset_backup本身不含全部状态。恢复仅全新名称和目录。回退优先保持当前目标和账本，使用已演练兼容发布；首次启动后不得直接选旧库／旧B0覆盖新状态。完整路径、B0/B1和命令见 [正式迁移交付](maintenance/第一阶段正式迁移收口交付.md)。本轮没有建设新电脑或完整离线安装包。

## 明确配置

以 `configs/deployment.example.json` 为模板自行建立被忽略的 `.local.json`。必须明确已安装解释器BJUT_PYTHON、其实际源码/安装目录BJUT_SOURCE_ROOT、VERSION、frontend/dist、collector根、parser源码根、外部parser安装根及已初始化的个人目标/状态。缺配置或版本/身份不一致拒绝；启动不初始化空库、不切换目标。不要将示例中的路径/端口直接当生产目标。

开发/隔离示例（先设置自己的BJUT_PYTHON）：

```powershell
./scripts/project.ps1 -Action check-version
./scripts/project.ps1 -Action build
./scripts/project.ps1 -Action dev -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action start -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action status -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action stop -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action setup -CheckOnly -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action parser-check -Config ./configs/isolated.local.json
./scripts/project.ps1 -Action test -Arguments @('-q','--tb=short','-rs')
./scripts/project.ps1 -Action audit
```

Vite开发代理必须显式BJUT_DEV_API_URL，限定回环HTTP；正式静态构建由API同源提供。采集器安装/策略测试用 `npm --prefix services/portal-collector ci --ignore-scripts` 和同前缀 `test`，现有锁不升级。

## 新环境与打包

后端新安装通过明确参数：`./scripts/project.ps1 -Action setup -Python <基础解释器> -Environment <全新绝对目录>`。已有环境拒绝覆盖；依赖按现有锁安装，版本检查先于安装。该操作不是生产升级授权；本轮未重装原环境。

离线wheel：`./scripts/project.ps1 -Action package -Arguments @('--output','<全新输出目录>')`。根VERSION是发布目标，pyproject版本仍为静态值，必须人工同批更新；check-version/build/setup/package检查两者一致，package核对wheel METADATA，运行时再核对已安装包与前端build-info。不会仅改VERSION便自动重写所有元数据。

解析主实现位于services/document-parser/src/worker.py，BJUT_PARSER_SOURCE_ROOT是源码根；当前BJUT_PARSER_ROOT绑定var/tools/document-parser中新建的解释器和Office。旧AssetRuntime安装原地保留，未作为当前运行依赖；实际DOC补验范围和限制见正式迁移交付。

## 运维与隔离验收

backup/restore必须明确BJUT_INFRA_ROOT/BJUT_PG_BIN/BJUT_PG_PORT和运行目标；只恢复到全新未占用目标，失败现场保留。通过统一入口的Arguments传入显式--target/--out或--bundle/--name/--home；不得借兼容默认值操作共享集群。

`./scripts/project.ps1 -Action acceptance -Arguments @('--output','D:/SoftwareProjects/BJUT-agent/backend/tests/_output/stage3-closeout-20261103/<全新目录>')` 调用当前stage3_acceptance，安装清洁快照wheel并创建合成PG/API/浏览器/恢复目标。端口55573/55574/55563/55564占用时拒绝，不停止未知进程。模型/向量/预检为测试替身，真实数据库/文件/来源/生命周期另列。不得把此命令用于生产目录或将Mock当真实模型验收。

旧Personal的P33.ps1、app/launcher.py与app/server.py日常代理已改为明确拒绝，原件留存；56份历史脚本未修改／运行。其他P/M历史工具和默认值不属于当前日常链，不用于本机维护。11-03“私有状态不迁／不操作生产”属于已替代的源码阶段边界；11-04按用户明确授权执行了本机维护迁移，完整限制和实际证据以正式迁移交付为准。
