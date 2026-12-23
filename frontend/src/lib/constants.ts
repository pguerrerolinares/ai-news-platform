export const TOPIC_LABELS: Record<string, string> = {
  models: 'Models',
  tools: 'Tools',
  papers: 'Papers',
  products: 'Products',
  open_source: 'Open Source',
  agents: 'Agents',
  regulation: 'Regulation',
}

export function safeUrl(url: string | null): string | null {
  if (!url) return null
  try {
    const u = new URL(url)
    return ['http:', 'https:'].includes(u.protocol) ? url : null
  } catch {
    return null
  }
}
