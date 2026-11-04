export function parseDate(raw) {
  const text = String(raw || '');
  const match = text.match(/(20\d{2})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})\s*日?(?:\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?/);
  if (!match) return null;
  const year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
  if (month < 1 || month > 12 || day < 1 || day > 31) return null;
  const value = new Date(Date.UTC(year, month - 1, day));
  if (value.getUTCFullYear() !== year || value.getUTCMonth() !== month - 1 || value.getUTCDate() !== day) return null;
  return `${match[1]}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

export function extractPublicationDates(value) {
  const text = String(value || '').slice(0, 30000);
  const date = String.raw`20\d{2}\s*(?:年|[-/.])\s*\d{1,2}\s*(?:月|[-/.])\s*\d{1,2}\s*日?(?:\s*\d{1,2}:\d{2}(?::\d{2})?)?`;
  const first = text.match(new RegExp(String.raw`(?<!最新)(?<!最近)(?<!最后)(?<!更新)(?<!修改)(?:首次(?:发布时间|发布)|最初发布时间|创建时间|发布时间|发布日期)\s*[：:]?\s*(${date})`, 'i'))?.[1] || null;
  const latest = text.match(new RegExp(String.raw`(?:最新(?:更新时间|修改时间|发布时间)|最近更新时间|最后(?:更新时间|修改时间)|更新时间|修改时间)\s*[：:]?\s*(${date})`, 'i'))?.[1] || null;
  return {
    first_published_at: first ? parseDate(first) : null,
    latest_published_at: latest ? parseDate(latest) : null,
    first_published_at_raw: first,
    latest_published_at_raw: latest,
  };
}
