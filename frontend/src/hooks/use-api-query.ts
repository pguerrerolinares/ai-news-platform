import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/lib/api'

/** Nothing is cached between mounts, so callers show their loading state on `isFetching`. */
export const UNCACHED = { gcTime: 0, networkMode: 'always' } as const

interface ApiQueryOptions {
  enabled?: boolean
  refetchInterval?: number
  refetchIntervalInBackground?: boolean
}

/**
 * GETs `path` on mount and whenever `path` or `params` change. After a failed
 * refetch `error` and the previous `data` coexist: check `error` first.
 */
export function useApiQuery<T>(
  path: string,
  params?: Record<string, string>,
  options?: ApiQueryOptions,
) {
  return useQuery({
    queryKey: [path, params],
    queryFn: ({ signal }) => apiGet<T>(path, params, signal),
    ...UNCACHED,
    ...options,
  })
}
