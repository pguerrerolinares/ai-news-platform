import { useState } from 'react'
import { addDays, format } from 'date-fns'
import { NewsCard } from '@/components/news-card'
import { Skeleton } from '@/components/ui/skeleton'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { DatePicker } from '@/components/date-picker'
import { IconChevronLeft, IconChevronRight, IconRefresh } from '@tabler/icons-react'
import type { Briefing } from '@/lib/types'
import { ApiError } from '@/lib/api'
import { useApiQuery } from '@/hooks/use-api-query'
import { useDocumentTitle } from '@/hooks/use-document-title'

function displayDate(date: Date): string {
  return date.toLocaleDateString('en-US', {
    weekday: 'long',
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  })
}

function formatGeneratedAt(iso: string): string {
  return new Date(iso).toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

export default function BriefingPage() {
  useDocumentTitle('Daily Briefing')
  const [currentDate, setCurrentDate] = useState<Date>(() => new Date())

  const dateStr = format(currentDate, 'yyyy-MM-dd')
  const { data, error, isFetching: loading, refetch } = useApiQuery<Briefing>(
    `/api/briefings/${dateStr}`,
  )
  const briefing = error ? undefined : data?.data
  const ungrouped = briefing?.items.filter((item) => item.coverage === null).length ?? 0
  const notFound = error instanceof ApiError && error.code === 'BRIEFING_NOT_FOUND'

  const isToday = format(new Date(), 'yyyy-MM-dd') === dateStr

  return (
    <div className="mx-auto max-w-2xl space-y-6 px-4">
      {/* Header */}
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">Daily Briefing</h2>
          <p className="text-sm text-muted-foreground">
            Pipeline run summary and news items for a given day
          </p>
        </div>
        <Button
          variant="ghost"
          size="icon"
          onClick={() => refetch()}
          title="Refresh"
        >
          <IconRefresh className="size-4" />
        </Button>
      </div>

      {/* Date navigation */}
      <div className="flex items-center justify-between rounded-lg border border-border bg-card px-4 py-2">
        <Button
          variant="ghost"
          size="icon"
          className="size-8"
          onClick={() => setCurrentDate((d) => addDays(d, -1))}
          aria-label="Previous day"
        >
          <IconChevronLeft className="size-4" />
        </Button>

        <div className="flex flex-col items-center gap-1">
          <p className="text-sm font-semibold">{displayDate(currentDate)}</p>
          <DatePicker
            value={currentDate}
            onChange={(d) => { if (d) setCurrentDate(d) }}
            toDate={new Date()}
            className="h-7 w-44 px-2 py-0 text-xs"
          />
        </div>

        <Button
          variant="ghost"
          size="icon"
          className="size-8"
          onClick={() => setCurrentDate((d) => addDays(d, 1))}
          disabled={isToday}
          aria-label="Next day"
        >
          <IconChevronRight className="size-4" />
        </Button>
      </div>

      {/* Loading */}
      {loading && (
        <div className="space-y-4">
          <Skeleton className="h-28 w-full rounded-lg" />
          <div className="space-y-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <Skeleton key={i} className="h-20 w-full rounded-lg" />
            ))}
          </div>
        </div>
      )}

      {/* Error */}
      {!loading && error && !notFound && (
        <div className="flex flex-col items-center gap-4 py-12">
          <p className="text-destructive">{error.message}</p>
          <Button variant="outline" onClick={() => refetch()}>
            <IconRefresh className="mr-2 size-4" /> Retry
          </Button>
        </div>
      )}

      {/* Not found / empty state */}
      {!loading && notFound && (
        <div className="flex flex-col items-center gap-2 py-16">
          <p className="text-lg font-medium">No briefing for this date</p>
          <p className="text-sm text-muted-foreground">
            The pipeline hasn't run for {displayDate(currentDate)} yet.
          </p>
        </div>
      )}

      {/* Briefing content */}
      {!loading && briefing && (
        <div className="space-y-6">
          {/* Stats summary card */}
          {briefing.generated_at != null ? (
            <div className="rounded-lg border border-border bg-card p-4 space-y-4">
              <div className="flex items-start justify-between gap-2">
                <h3 className="text-sm font-semibold text-muted-foreground uppercase tracking-wide">
                  Pipeline Summary
                </h3>
                <span className="text-xs text-muted-foreground">
                  Generated {formatGeneratedAt(briefing.generated_at)}
                </span>
              </div>

              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
                <StatCell label="Extracted" value={briefing.items_extracted} />
                <StatCell label="After dedup" value={briefing.items_after_dedup} />
                <StatCell label="Filtered" value={briefing.items_filtered} />
                <StatCell label="Total items" value={briefing.total_items} />
                <StatCell label="Trending" value={briefing.trending_count} />
                {briefing.duration_seconds != null && (
                  <StatCell label="Duration" value={`${briefing.duration_seconds.toFixed(1)}s`} />
                )}
              </div>

              {briefing.sources_used && briefing.sources_used.sources.length > 0 && (
                <div className="space-y-1.5">
                  <span className="text-xs text-muted-foreground">Sources</span>
                  <div className="flex flex-wrap gap-1.5">
                    {briefing.sources_used.sources.map((src) => (
                      <Badge key={src} variant="secondary" className="text-xs">
                        {src}
                      </Badge>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="rounded-lg border border-border bg-card px-4 py-3">
              <p className="text-xs text-muted-foreground">
                No pipeline summary recorded for this date.
              </p>
            </div>
          )}

          {/* Items list */}
          {briefing.items.length === 0 ? (
            <p className="py-8 text-center text-muted-foreground">
              No items in this briefing
            </p>
          ) : (
            <div className="space-y-4">
              <p className="text-sm text-muted-foreground">
                {briefing.items.length} {briefing.items.length !== 1 ? 'stories' : 'story'}
                {data?.totalCount != null &&
                  ` · ${data.totalCount} item${data.totalCount !== 1 ? 's' : ''} on this date`}
              </p>
              {ungrouped > 0 && (
                <p className="text-xs text-muted-foreground">
                  {ungrouped} not compared with the rest yet: may repeat a story.
                </p>
              )}
              {briefing.items.map((item) => (
                <NewsCard key={item.id} item={item} coverage={item.coverage} />
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function StatCell({ label, value }: { label: string; value: number | string | null }) {
  return (
    <div className="flex flex-col gap-0.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-lg font-bold tabular-nums">
        {value ?? '—'}
      </span>
    </div>
  )
}
