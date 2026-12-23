import { NavLink, useLocation, useNavigate } from 'react-router'
import { ThemeToggle } from '@/components/theme-toggle'
import { useScrollDirection } from '@/hooks/use-scroll-direction'
import { PillTabs } from '@/components/pill-tabs'

const NAV_ITEMS = [
  { value: '/', label: 'Latest' },
  { value: '/top', label: 'Top' },
  { value: '/timeline', label: 'Timeline' },
  { value: '/briefing', label: 'Briefing' },
  { value: '/search', label: 'Search' },
  { value: '/discover', label: 'Discover' },
  { value: '/admin', label: 'Admin' },
]

export function AppNav() {
  const scrollDir = useScrollDirection()
  const navigate = useNavigate()
  const { pathname } = useLocation()

  // Map the current pathname to the nearest nav value.
  // "/" is the fallback; all others match if pathname starts with the link's path.
  const activeValue =
    NAV_ITEMS.find(({ value }) => value !== '/' && pathname.startsWith(value))?.value ?? '/'

  return (
    <header
      className={`sticky z-50 bg-background/80 backdrop-blur-sm transition-[top] duration-300 ${
        scrollDir === 'down' ? '-top-24' : 'top-0'
      }`}
    >
      <div className="mx-auto flex h-12 max-w-2xl items-center px-4">
        <NavLink to="/" className="text-lg font-bold tracking-tight">
          AI News
        </NavLink>
        <div className="ml-auto flex items-center gap-1">
          <ThemeToggle />
        </div>
      </div>
      {/* Horizontally scrollable pill nav — same PillTabs component as topic filter */}
      <div className="relative mx-auto max-w-2xl">
        <PillTabs
          items={NAV_ITEMS}
          value={activeValue}
          onValueChange={(to) => navigate(to)}
          className="px-4 pb-0 pt-0"
        />
        <div
          className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-background to-transparent sm:hidden"
          aria-hidden
        />
      </div>
    </header>
  )
}
