import MarkdownIt from 'markdown-it'

const markdown = new MarkdownIt({ html: false, linkify: false, typographer: false, breaks: true })
markdown.renderer.rules.image = () => ''
markdown.renderer.rules.table_open = () => '<div class="markdown-table-scroll" role="region" aria-label="回答表格，可横向滚动" tabindex="0"><table>'
markdown.renderer.rules.table_close = () => '</table></div>'

const defaultLinkOpen = markdown.renderer.rules.link_open || ((tokens, index, options, environment, renderer) =>
  renderer.renderToken(tokens, index, options))
markdown.renderer.rules.link_open = (tokens, index, options, environment, renderer) => {
  tokens[index].attrSet('target', '_blank')
  tokens[index].attrSet('rel', 'noopener noreferrer')
  return defaultLinkOpen(tokens, index, options, environment, renderer)
}

function isLeadingPageChrome(line) {
  const text = line.trim()
  return !text
    || ((text.startsWith('![') || text.startsWith('[![')) && text.includes(']('))
    || /^\(?https?:\/\/\S+\)?$/.test(text)
    || /^-{3,}$/.test(text)
    || /^\s*(?:[-*+]\s*)?\[[^\]]+\]\(https?:\/\/[^)\s]+\)(?:\s+(?:[-*+]\s*)?\[[^\]]+\]\(https?:\/\/[^)\s]+\))*\s*$/.test(line)
}

export function trimLeadingPageChrome(value) {
  const original = String(value || '')
  const lines = original.split(/\r?\n/)
  let firstContent = 0
  while (firstContent < lines.length && isLeadingPageChrome(lines[firstContent])) firstContent++
  const visibleLines = lines.slice(firstContent).filter((line, index) =>
    !(index < 12 && /当前位置[：:]/.test(line)))
  const trimmed = visibleLines.join('\n').trim()
  return trimmed || original.trim()
}

export function renderMarkdown(content, { trimNavigation = false } = {}) {
  const source = trimNavigation ? trimLeadingPageChrome(content) : String(content || '')
  return markdown.render(source)
}
