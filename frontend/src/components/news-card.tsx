import { Badge } from '@/components/ui/badge'
import { TOPIC_LABELS, safeUrl } from '@/lib/constants'
import type { CoverageItem, NewsItem } from '@/lib/types'
import { IconTrendingUp, IconWorldWww } from '@tabler/icons-react'
import {
  SiYcombinator,
  SiGithub,
  SiArxiv,
  SiReddit,
  SiRss,
  SiHuggingface,
} from '@icons-pack/react-simple-icons'
import type { ComponentType, SVGProps } from 'react'

const SOURCE_ICONS: Record<string, { icon: ComponentType<SVGProps<SVGSVGElement>>; color: string }> = {
  hackernews: { icon: SiYcombinator, color: '#F0652F' },
  github: { icon: SiGithub, color: 'currentColor' },
  github_search: { icon: SiGithub, color: 'currentColor' },
  arxiv: { icon: SiArxiv, color: '#B31B1B' },
  reddit: { icon: SiReddit, color: '#FF4500' },
  rss: { icon: SiRss, color: '#FFA500' },
  huggingface: { icon: SiHuggingface, color: '#FFD21E' },
  webscraper: { icon: IconWorldWww, color: '#06B6D4' },
}

function timeAgo(dateStr: string): string {
  const diff = Date.now() - new Date(dateStr).getTime()
  const minutes = Math.floor(diff / 60000)
  if (minutes < 1) return 'now'
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours}h`
  const days = Math.floor(hours / 24)
  return `${days}d`
}

function extractDomain(url: string | null): string {
  if (!url) return ''
  try {
    return new URL(url).hostname.replace('www.', '')
  } catch {
    return ''
  }
}

function Coverage({ items }: { items: CoverageItem[] }) {
  return (
    <details className="mt-2 text-sm">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground hover:text-foreground">
        {items.length} more on this story
      </summary>
      <ul className="mt-2 space-y-1.5 border-l border-border pl-3">
        {items.map((item) => {
          const href = safeUrl(item.url)
          return (
            <li key={item.id}>
              {href ? (
                <a href={href} target="_blank" rel="noopener noreferrer" className="hover:underline">
                  {item.title}
                </a>
              ) : (
                item.title
              )}
              <span className="ml-1.5 text-xs text-muted-foreground">
                {extractDomain(item.url) || item.source} · {timeAgo(item.published_at ?? item.created_at)}
              </span>
            </li>
          )
        })}
      </ul>
    </details>
  )
}

export function NewsCard({ item, coverage }: { item: NewsItem; coverage?: CoverageItem[] | null }) {
  const href = safeUrl(item.url)
  const domain = extractDomain(item.url)
  const source = SOURCE_ICONS[item.source]

  return (
    <article className="border-b border-border pb-4 transition-colors hover:bg-accent/50">
      <div className="flex items-center gap-1.5 text-xs text-muted-foreground mb-1.5">
        {source ? (
          <source.icon className="size-4" style={{ color: source.color }} />
        ) : (
          <Badge variant="outline" className="text-xs">
            {item.source}
          </Badge>
        )}
        {domain && (
          <>
            <span>·</span>
            <span>{domain}</span>
          </>
        )}
        {item.published_at && (
          <>
            <span>·</span>
            <span>{timeAgo(item.published_at)}</span>
          </>
        )}
      </div>

      <h3 className="text-base font-semibold leading-snug mb-1 line-clamp-2">
        {href ? (
          <a
            href={href}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:underline"
          >
            {item.title}
          </a>
        ) : (
          item.title
        )}
      </h3>

      {item.summary && (
        <p className="text-sm text-muted-foreground line-clamp-2 mb-1.5">
          {item.summary}
        </p>
      )}

      <div className="flex items-center gap-2">
        {item.topic && (
          <Badge variant="secondary" className="text-xs">
            {TOPIC_LABELS[item.topic] ?? item.topic}
          </Badge>
        )}
        {item.score != null && (
          <span className="ml-auto flex items-center gap-0.5 text-xs font-semibold text-muted-foreground">
            <IconTrendingUp className="size-3" />
            {item.score.toLocaleString()}
          </span>
        )}
      </div>

      {coverage && coverage.length > 0 && <Coverage items={coverage} />}
    </article>
  )
}
