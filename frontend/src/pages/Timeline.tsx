import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { endOfMonth, format, startOfMonth } from 'date-fns'
import { CalendarHeatmap } from '@/components/calendar-heatmap'
import { TopicFilter } from '@/components/topic-filter'
import { NewsCard } from '@/components/news-card'
import { Skeleton } from '@/components/ui/skeleton'
import { Button } from '@/components/ui/button'
import { apiGet } from '@/lib/api'
import { IconRefresh } from '@tabler/icons-react'
import type { StatsDateItem, StatsGroupDateItem, NewsItem } from '@/lib/types'
import { UNCACHED, useApiQuery } from '@/hooks/use-api-query'
import { useDocumentTitle } from '@/hooks/use-document-title'

export default function Timeline() {
  useDocumentTitle('Timeline')
  const [viewDate, setViewDate] = useState(() => new Date())
  const [selectedDate, setSelectedDate] = useState<string | null>(
    () => new Date().toISOString().split('T')[0],
  )
  const [activeTopic, setActiveTopic] = useState('all')

  // Heatmap + topic stats for the visible month
  const range = {
    date_from: format(startOfMonth(viewDate), 'yyyy-MM-dd'),
    date_to: format(endOfMonth(viewDate), 'yyyy-MM-dd'),
  }
  const month = useQuery({
    queryKey: ['timeline-month', range],
    queryFn: async ({ signal }) => {
      const [heatmap, topics] = await Promise.all([
        apiGet<StatsDateItem[]>('/api/stats/by-date', range, signal),
        apiGet<StatsGroupDateItem[]>('/api/stats/by-topic-date', range, signal),
      ])
      return { heatmap: heatmap.data, topics: topics.data }
    },
    ...UNCACHED,
  })
  // A failed load shows an empty month, even if an earlier one succeeded
  const { heatmap, topics } = (!month.isError && month.data) || { heatmap: [], topics: [] }

  const day = useApiQuery<NewsItem[]>(
    `/api/items/by-date/${selectedDate}`,
    { limit: '100' },
    { enabled: selectedDate !== null },
  )
  const dayItems = day.data?.data ?? []
  const filteredItems = dayItems.filter(
    (item) => activeTopic === 'all' || (item.topic ?? 'uncategorized') === activeTopic,
  )

  const handleSelectDate = (date: string) => {
    if (selectedDate === date) {
      setSelectedDate(null)
      return
    }
    setSelectedDate(date)
    setActiveTopic('all')
  }

  const handleMonthChange = (date: Date) => {
    setViewDate(date)
    setSelectedDate(null)
  }

  const dateTopics = topics.filter((d) => d.date === selectedDate)
  const dateTotal = dateTopics.reduce((sum, d) => sum + d.count, 0)

  return (
    <div className="mx-auto max-w-2xl space-y-6 px-4">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">Timeline</h2>
          <p className="text-sm text-muted-foreground">
            Activity heatmap and topic breakdown over time
          </p>
        </div>
        <Button variant="ghost" size="icon" onClick={() => month.refetch()} title="Refresh">
          <IconRefresh className="size-4" />
        </Button>
      </div>

      <CalendarHeatmap
        data={heatmap}
        loading={month.isFetching}
        month={viewDate}
        selectedDate={selectedDate}
        onSelectDate={handleSelectDate}
        onMonthChange={handleMonthChange}
      />

      {selectedDate && (
        <div className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-lg font-semibold">{selectedDate}</h3>
            <span className="text-sm text-muted-foreground">
              {dateTotal} items across {dateTopics.length} topics
            </span>
          </div>

          {day.isFetching && (
            <div className="space-y-3">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-20 w-full rounded-lg" />
              ))}
            </div>
          )}

          {!day.isFetching && day.error && (
            <div className="flex flex-col items-center gap-4 py-12">
              <p className="text-destructive">{day.error.message}</p>
              <Button
                variant="outline"
                onClick={() => day.refetch()}
              >
                <IconRefresh className="mr-2 size-4" /> Retry
              </Button>
            </div>
          )}

          {!day.isFetching && !day.error && dayItems.length === 0 && (
            <p className="py-8 text-center text-muted-foreground">
              No items for this date
            </p>
          )}

          {!day.isFetching && !day.error && dayItems.length > 0 && (
            <>
              <TopicFilter value={activeTopic} onChange={setActiveTopic} />
              <div className="space-y-4">
                {filteredItems.map((item) => (
                  <NewsCard key={item.id} item={item} />
                ))}
              </div>
              {filteredItems.length === 0 && (
                <p className="py-8 text-center text-muted-foreground">
                  No items for this topic
                </p>
              )}
            </>
          )}
        </div>
      )}

    </div>
  )
}
