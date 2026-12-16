# KoreAI Control Center (frontend)

Next.js 14 + React 18 + TypeScript + TailwindCSS. Phase 1 scope: a status
overview that reports the health of the KoreAI backend.

## Implemented

- `/` Overview: polls the backend health every 15 s and shows Healthy,
  Degraded (backend answered with a status other than `ok`), or Unreachable
  (network error, timeout after 5 s, HTTP error, or invalid payload), plus
  version, service, environment, latency and last check time.
- `/api/health`: server-side route that calls `GET {API_URL}/health` on the
  backend. The browser never calls the backend directly, so the backend needs
  no CORS and its address is a runtime setting. Error messages sent to the
  browser do not include the backend URL.

## Prototype carried over

- `/dashboard` is the earlier experimental dashboard (charts, policy form,
  telemetry store). Its data is simulated and it is not connected to the
  backend. It is kept unchanged apart from a label saying so.

## Configuration

| Variable | Purpose | Default |
| --- | --- | --- |
| `API_URL` | Backend base URL, read by the Next.js server at runtime | `http://localhost:8000` |
| `NEXT_PUBLIC_API_URL` | Fallback if `API_URL` is unset | — |

## Scripts

```bash
npm ci
npm run dev        # http://localhost:3000
npm run lint
npm run typecheck
npm test           # vitest: health client, config, status card
npm run build      # standalone output for Docker
```

## Structure

```
src/
├── app/            # routes (overview, prototype dashboard, /api/health)
├── components/     # shared UI (dashboard shell, prototype widgets)
├── features/status # backend health card, polling hook
├── hooks/          # prototype telemetry simulation
└── lib/            # config and API clients
```
