# 源码审计与归档

`./scripts/project.ps1 -Action audit`（需 BJUT_PYTHON）。唯一实现 archive_source.py，旧 docs/maintenance/archive_source.py 是命令兼容代理。

明确白名单覆盖 backend/src、frontend、services、scripts 和 configs/deployment.example.json，排除私有数据、登录态、模型/解释器安装、真实部署配置及运行输出。未暂存的显式已迁移删除路径从工作树清单剔除；未任意忽略缺文件。--output 只允许 backend/tests/_output/source-audit 内的新目录；逐条 SHA-256 核对压缩包。
