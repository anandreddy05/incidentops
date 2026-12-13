# Frontend

The dashboard in `frontend/` (plan Step 11, ✅ 2026-12-12). Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS 4, npm. Nothing else is installed: no state, data-fetching, chart or component library.

## Pages

| Path | Shows | Reads |
|---|---|---|
| `/` | Incidents with a status filter, 20 per page; marks those that need a decision | `GET /incidents` every 5 s |
| `/incidents/[id]` | Status (editable), the decision ("Do you know this error?": **Let the agents handle it** or **I know it, I’ll fix it**), events with exception and stack trace, investigations | `GET /incidents/{id}`, `/events`, `/investigations` every 5 s |
| `/investigations/[id]` | Status, classification (code defect or operational incident) and what happens next, confidence, usage, root cause, function to change, evidence with code, suggested actions, step timeline; for code defects the newest fix: status (review and publishing included), tests, diff, pull request link, steps, start or retry; approve and reject follow in Step 16 | `GET /investigations/{id}` and `/steps` every 2 s while it runs, then `/snippets`; `/remediations` every 5 s, every 2 s while one runs |
| `/metrics` | Outcomes, categories, tokens, cost, latency | `GET /metrics/summary` every 10 s |

## Structure

```text
frontend/src/
├── app/          # routes: server components that only pass the ID on; layout, styles
├── components/   # client components: one *-view per page, report, step timeline, ...
└── lib/          # api.ts (types and requests), use-api.ts (reading and polling), format.ts
```

The types in `lib/api.ts` are written by hand and mirror `backend/src/incidentops_api/schemas`: change both together.

## Decisions

- **Same origin.** `next.config.ts` forwards `/api/*` to the backend (`INCIDENTOPS_API_URL`, default `http://127.0.0.1:8000`), so the backend has no CORS settings. `next build` stores the value.
- **Localhost only.** There is no login (B13), so `npm run dev` and `npm start` listen on 127.0.0.1. Port 3100, because the lab's Grafana uses 3000.
- **Polling, not push.** Runs take seconds to minutes and steps are stored as they finish. Everything is read in the browser; nothing is cached or rendered from data on the server, so the generated `cacheComponents` and `partialPrefetching` options are off.
- **A person decides on every incident** before an agent starts; the backend enforces it ([backend.md](backend.md#human-decision)). One click approves both agents. An investigation left `pending` (no LLM configured) is reused by the next click.
- **No overclaiming.** The confidence is labeled as the model's own and uncalibrated. "Reference verified" is explained as "exists", not "is right". A cost of 0 reads "Not tracked".
- **Code is the current checkout**, not the code at the time of the investigation, and the page says so. After a fix, an old report appears next to the fixed code. Storing the source needs the revision model, which is deferred.
- **No React Flow** (optional in the plan): the timeline already shows which symbols the agent read.

## Checks

`npm run lint`, `npm run typecheck` and `npm run build`. There is no frontend test suite; the flow was verified in a browser ([plan.md](../../plan.md) Step 11).
