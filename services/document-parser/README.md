# 文档解析工作进程

唯一解析主实现 src/worker.py，通过 stdin JSON {path,name,output,ocr_provider} / stdout JSON 与后端通信。backend/src/parsing/asset_parser.py 只转接此实现，AssetService 调度独立解释器运行此文件。工作进程保持断网，默认只渲染待识别图片；后端使用同一.env中的百炼OCR配置识别并回填文字。日常服务不加载RapidOCR/ONNX模型，旧模型文件仅作为历史安装遗留，不参与运行。

BJUT_PARSER_SOURCE_ROOT 指向本目录；BJUT_PARSER_ROOT 指向独立安装根，当前本机为 var/tools/document-parser，其中包含 .venv/Scripts/python.exe 与私有 office-runtime.json；原件和解析输出在 BJUT_RUNTIME_ROOT 对应目标内，不写源码目录。

检查现有安装：设置这两个根后 `./scripts/project.ps1 -Action parser-check`，只做依赖/导入检查。显式新安装见 scripts/setup/parser.ps1，拒绝覆盖已有安装根；本轮未安装/升级原环境。Office 示例的旧路径仅说明显式外部安装位置，不能自动复制真实配置。DOC 必须实际通过既有 WSL unshare 断网转换，不能用模块导入冒充转换。
