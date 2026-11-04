// Derive presentation from validated citations without changing answer facts.
export function buildAnswerPresentation(answer) {
  const paragraphs = answer?.paragraphs || []
  const sources = new Map((answer?.sources || []).map(source => [source.citation_id, source]))
  const subjects = new Map()
  const owners = paragraphs.map(paragraph => {
    const keys = new Set()
    for (const id of paragraph.source_ids || []) {
      const source = sources.get(id)
      if (!source?.title) return null
      const key = Number.isInteger(source.document_id)
        ? `${source.space_id || ''}:document:${source.document_id}`
        : source.url
      if (!key) return null
      keys.add(key)
      subjects.set(key, source.title.replace(/\s+/g, ' ').trim())
    }
    return keys.size === 1 ? [...keys][0] : null
  })
  const separated = answer?.status === 'ok' && owners.every(Boolean) && new Set(owners).size > 1
  const competitions = separated && [...subjects.values()].every(title => /竞赛|比赛|大赛/.test(title))
  return {
    introduction: separated
      ? competitions
        ? '下面分别整理各项竞赛的参赛要求、时间安排和报名方式，方便你比较和选择。'
        : '下面按事项分别整理主要信息，方便查看各自的要求和安排。'
      : '',
    paragraphs: paragraphs.map((paragraph, index) => ({
      ...paragraph,
      subjectTitle: separated && owners[index] !== owners[index - 1] ? subjects.get(owners[index]) : '',
    })),
  }
}

export function copyableAnswerText(answer) {
  const presentation = buildAnswerPresentation(answer)
  const escapeMarkdown = text => text.replace(/([\\`*_[\]<>])/g, '\\$1')
  return [presentation.introduction, ...presentation.paragraphs.map(paragraph => {
    const heading = paragraph.subjectTitle ? `**${escapeMarkdown(paragraph.subjectTitle)}**\n\n` : ''
    const contexts = (paragraph.scope_contexts || []).map(context => `所属上文（原文）：${context}\n`).join('')
    const citations = (paragraph.source_ids || []).map(id => `[${id}]`).join('')
    return `${heading}${contexts}${paragraph.text} ${citations}`
  })].filter(Boolean).join('\n\n')
}
