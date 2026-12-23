# AI News — frontend

React 19 + Vite + Tailwind CSS 4 + shadcn/ui, managed with bun.

```bash
bun install
bun run dev        # against the API at VITE_API_URL (default http://localhost:8000)
bun run dev:prod   # against the production API, through the Vite proxy
bun run build      # type-check + production build into dist/
bun run lint
bun run test
```

Pages live in `src/pages`, routed from `src/App.tsx`. `src/lib/api.ts` handles the guest token.
`src/components/ui` holds shadcn/ui components: add missing ones with `bunx shadcn add <name>`.
