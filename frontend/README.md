> 2026-11-03第三项：FAQ和资料停用/恢复产品功能已移除，历史数据与来源保护保留。当前工程入口为scripts/project.ps1，命令及发布版本静态校验关系见根docs/SETUP.md；以下旧阶段内容只作历史，不作为当前操作指令。

# 唯一产品前端

以原 Personal/frontend 当前页面为基线，保留会话、资料、门户、附件、来源和 FAQ/停用恢复组件。旧根公网界面覆盖前的原件和差异在 backend/tests/_output/stage2-relocation-20261103/before 与 frontend-differences.json。

根目录执行 `./scripts/project.ps1 -Action build`。开发前显式设置 `BJUT_DEV_API_URL=http://127.0.0.1:<隔离API端口>`，再执行 `./scripts/project.ps1 -Action dev`；缺失或非回环 HTTP 代理拒绝。正式构建由后端同源提供，版本取根 VERSION，生成 dist/build-info.json。node_modules、dist 不提交。
