function normalize(value) {
  return value.normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu, '')
}

export function localMaterialMatches(question, documents) {
  const query = normalize(question)
  const matches = []
  for (const document of documents) {
    if (!document.enabled) continue
    const title = normalize(document.title)
    if (title && query.includes(title)) {
      matches.push({ document, fullTitle: true, length: title.length })
      continue
    }
    // A notice title can start with a department name or category the user omitted.
    for (let length = Math.min(title.length - 1, query.length); length >= 10; length--) {
      if (!query.includes(title.slice(-length))) continue
      matches.push({ document, fullTitle: false, length })
      break
    }
  }
  return matches
    .sort((a, b) => Number(b.fullTitle) - Number(a.fullTitle) || b.length - a.length)
    .slice(0, 5)
    .map(match => match.document)
}
