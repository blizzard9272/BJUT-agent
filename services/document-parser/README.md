# 离线文档解析工作进程

唯一解析主实现 src/worker.py，通过 stdin JSON {path,name,output} / stdout JSON 与后端通信。backend/src/parsing/asset_parser.py 只转接此实现，AssetService 调度独立解释器运行此文件。

BJUT_PARSER_SOURCE_ROOT 指向本目录；BJUT_PARSER_ROOT 指向原 AssetRuntime 安装根，其中 .venv/Scripts/python.exe 与私有 office-runtime.json 保留原地；运行原件/解析输出在 BJUT_RUNTIME_ROOT 对应新目标，不写源码目录。

检查现有安装：设置这两个根后 `./scripts/project.ps1 -Action parser-check`，只做依赖/导入检查。显式新安装见 scripts/setup/parser.ps1，拒绝覆盖已有安装根；本轮未安装/升级原环境。Office 示例的旧路径仅说明显式外部安装位置，不能自动复制真实配置。DOC 必须实际通过既有 WSL unshare 断网转换，不能用模块导入冒充转换。
