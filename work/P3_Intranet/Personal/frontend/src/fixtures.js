// Independent UI fixtures. No imported prototype storage or real school information.
export const questions = ['招生章程在哪里查看？', '如何找到研究生院通知？', '已收录哪些公开资料？']
export const sources = {
  web: {
    title: '硕士招生章程', kind: 'web', published: '原文日期', collected: '示例时间', checked: '示例时间',
    body: '你可以从北京工业大学研究生招生网查找对应年度的招生章程。请先确认申请年度，再核对报考条件、专业目录与报名说明。此段是界面演示内容，具体规定以学校对应年度原文为准。',
  },
  file: {
    title: '招生说明.pdf', kind: 'file', published: '原文日期', collected: '示例时间', checked: '示例时间',
    body: '按页预览提取文字，核对表格对应关系与阅读顺序。文件引用保留原件文件名和PDF页码。这里使用的是公开资料示例，实际下载内容为演示TXT。',
  },
}
