# 版本管理与首次提交

## 当前版本边界

产品源码版本记录在根目录`VERSION`，本次为`0.1.0`。旧后端`APP_VERSION`是阶段兼容字段，与产品版本不同；本次没有为了对齐数字修改运行时版本。

当前任务整理源码和归档范围；不创建正式仓库、不暂存、不提交、不创建标签、不推送。现有应用和浏览器不重载。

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

## 首次本地提交（后续明确安排时执行）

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

上述命令是下一阶段步骤，本次未执行。已有文件被Git跟踪后，忽略规则不能自动取消跟踪；工具检查已跟踪文件有助于拦截错误范围。

## 后续迭代

- 以可验收的业务结果组织小提交，先修已知问题，再扩展功能。
- 数据与源码分别备份；Git回退不等于数据库迁移回退。
- 真实调用、缓存和合成结果分开记录。新数据使旧引用失效时，不通过绕过校验恢复旧答案。
- 在自然跨日更新与持续运行补验前，不把个人内测版改称多人生产部署。
