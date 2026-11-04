# 门户采集独立进程

唯一实现 src/collector.mjs；策略与浏览器合同测试在 tests。

`npm --prefix services/portal-collector ci --ignore-scripts`；`npm --prefix services/portal-collector test`。

后端 CollectorRuntime 用 BJUT_COLLECTOR_ROOT 显式指向此目录，端口由 BJUT_COLLECTOR_PORT/BJUT_PROXY_PORT 配置（默认18106/18105）。Node 子进程只接收独立 P33_PRIVATE_DIR、token及端口，不在源码目录发现用户 profile。精确目的地与进程身份保护保持；不得借迁移启停生产或连接用户浏览器。

测试 fixtures/preload.mjs 只供显式 node --import 的合成验收；强制限定隔离目录、临时 profile、本机套接字及合成响应，生产代码不导入它。
