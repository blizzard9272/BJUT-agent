# 后端

唯一产品实现为 `src`，入口 `src/main.py:create_app`。`src/api/application.py` 提供共享接口，由产品入口组合。依赖与包配置见 `pyproject.toml` 和 `requirements.lock.txt`；迁移在 `migrations`，当前功能回归在 `tests`。

启动、测试和配置步骤见根 [README](../README.md)、[安装说明](../docs/SETUP.md) 和 [测试说明](../docs/TESTING.md)。不从 backend 根目录的历史兼容代理启动服务。
