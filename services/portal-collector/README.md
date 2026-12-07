# 门户采集独立进程

唯一实现 src/collector.mjs；发布源码包含src下运行模块。

安装依赖：`npm --prefix services/portal-collector ci --ignore-scripts`。由后端运行管理器按显式配置启动。

后端 CollectorRuntime 用 BJUT_COLLECTOR_ROOT 显式指向此目录，端口由 BJUT_COLLECTOR_PORT/BJUT_PROXY_PORT 配置（默认18106/18105）。Node 子进程只接收独立 P33_PRIVATE_DIR、token及端口，不在源码目录发现用户 profile。精确目的地与进程身份保护保持；不得借迁移启停生产或连接用户浏览器。

离线回归与合成夹具保留在开发者本机，不随当前源码发布。具备本机测试套件时可使用 `node --test services/portal-collector/tests/*.test.mjs`。真实浏览器状态、登录态及历史验收环境只保存在本机 var 中。
