# 版本管理与首次提交

## 第三阶段源码检查点（2026-11-08）

本次授权提交并推送main，固定注释标签`stage3-20261108`；产品/安装包版本仍为0.1.0，既有v0.1.0标签不移动，不切换正在运行的服务。

本版本排除测试目录、模拟供应商、演示/验收/探针程序、旧work和tools入口、私有环境、数据、凭据、浏览器状态及构建产物。既有测试与证据只退出Git跟踪，本机文件保留；正式迁移、授权管理和备份恢复工具继续发布。日常工程入口不再提供指向未发布测试程序的test/acceptance动作。

发布前使用`scripts/release/archive_source.py --check`及暂存区检查；归档审计结果写入被忽略的var/releases/source-audit。仅暂存明确的生产源码、依赖、迁移、模板、发布说明及范围删除，不使用git add .；不强推、不清除运行资料。下方较早记录的测试纳入范围及work/tools兼容入口已被本节替代。

## 2026-11-04：第一阶段重构本地检查点

当前工程以backend/src、frontend、services、scripts为规范源码，var为私有运行状态；旧P/M路径中仅保留已登记的历史/兼容材料。正式日常入口使用scripts/project.ps1。下方首次归档布局和命令按历史背景阅读。

本轮用户授权创建本地Git提交，作为工程重构、功能裁剪及正式迁移的人工验收检查点；不包含推送或新标签授权，根VERSION及既有v0.1.0标签保持。源码技术验收已通过，用户人工验收尚在进行。

提交前运行当前scripts/release/archive_source.py --check，核对候选清单、私有路径/凭据及真实内容排除、依赖锁和当前回归记录；只暂存明确源码/测试/模板/文档及已迁旧路径删除，不纳入var、依赖/构建目录或忽略的验证脚本。真实运行内容和备份保持本机，不因提交停止或重启服务。Git回退不能直接回退已迁移的数据、账本和进程身份。

## 当前版本边界

产品源码版本记录在根目录`VERSION`，本次为`0.1.0`。旧后端`APP_VERSION`是阶段兼容字段，与产品版本不同；本次没有为了对齐数字修改运行时版本。

2026-10-24按用户新授权完成Git初始化、首次提交、`v0.1.0`注释标签及GitHub推送，替代此前仅归档不提交的阶段边界。远端为私有仓库`https://github.com/blizzard9272/BJUT-agent`，默认分支`main`，本地跟踪`origin/main`。现有应用和浏览器未重载。

## 纳入与排除

纳入：公共后端/迁移/已有测试、公网前端、P3.3应用/采集器/前端/已有测试、必要原启动脚本、依赖锁文件、配置模板与初版文档。

排除：`.env`、数据库和凭据、原件/正文、账本/回执、浏览器profile/Cookie、精确地址许可、模型、依赖目录、构建产物、截图/诊断/运行日志、历史实验副本。

根`.gitignore`默认排除未知顶层目录，并沿`work/P3_Intranet/Personal`逐层开放源码。不能恢复成一条`work/`忽略全部，也不能直接取消整个`work/`的忽略。未来新增目录需要显式补充归档规则和复查。

## 只读范围检查与源码归档

```powershell
python docs/maintenance/archive_source.py --check
python docs/maintenance/archive_source.py --output work/releases/my-source-snapshot
```

工具只在`work/releases/`创建独立Git审查目录以使用真实忽略规则，或在已有正式仓库读取已跟踪/未跟踪候选；不写正式`.git`或index。归档输出位置必须在`work/releases/`内、使用全新目录，且不能复用带文件的旧目录。

工具检查关键源码遗漏、私有路径误纳入、异常大文件、常见凭据字面量及大小写路径冲突，报告只列路径/类别/计数，不打印匹配秘密。该检查不是对所有形式秘密的完备证明；首次提交仍需人工查看候选清单。输出含源码ZIP、SHA256、逐文件清单与检查报告，不含数据库恢复包。

## 首次提交参考（已经完成，无需重复初始化）

```powershell
git init -b main
python docs/maintenance/archive_source.py --check
git add -- .
git diff --cached --stat
git diff --cached --name-only
# 人工核对候选后再提交：
git commit -m "chore: archive v0.1.0 personal preview"
git tag v0.1.0
```

上述首次提交与标签已完成，标签指向`d7fdaf01b2ce143364bc5a7757fc396c5a002380`，已与原始源码ZIP逐文件核对。之后的文档状态更新单独提交，不移动初版标签。已有文件被Git跟踪后，忽略规则不能自动取消跟踪；工具检查已跟踪文件有助于拦截错误范围。

## 日常迭代

在项目根目录操作，每次只暂存本轮实际改动的源码或文档：

```powershell
git status --short
python docs/maintenance/archive_source.py --check
git add -- <本轮修改的文件路径>
git diff --cached --stat
git commit -m "描述本轮改动"
git push origin main
```

已有`v0.1.0`标签保持不变。下一版本完成独立验收后再新建版本标签；不强推、不为了让Git干净清除数据库或运行材料。

## 后续迭代

- 以可验收的业务结果组织小提交，先修已知问题，再扩展功能。
- 数据与源码分别备份；Git回退不等于数据库迁移回退。
- 真实调用、缓存和合成结果分开记录。新数据使旧引用失效时，不通过绕过校验恢复旧答案。
- 在自然跨日更新与持续运行补验前，不把个人内测版改称多人生产部署。
