# 唯一产品前端

Vue 3 单页应用，包含会话问答、资料管理、门户、附件和来源核对。保留当前界面与用户微调。

安装：`npm --prefix frontend ci`；构建：`npm --prefix frontend run build`。开发时设置 `BJUT_DEV_API_URL=http://127.0.0.1:8094` 后执行 `scripts/project.ps1 -Action dev`。正式构建由后端同源提供，版本取根 VERSION，产物在 dist 中，不提交。

完整配置与测试见根 README 和 docs/SETUP.md、docs/TESTING.md。
