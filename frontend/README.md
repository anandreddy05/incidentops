# IncidentOps dashboard

Next.js dashboard for incidents, investigations and their traces. It needs the
backend on port 8000.

```bash
npm install
npm run dev        # http://localhost:3100
npm run lint
npm run typecheck
npm run build
```

`/api/*` is forwarded to the backend; set `INCIDENTOPS_API_URL` if it is not at
`http://127.0.0.1:8000`. There is no login, so the server listens on localhost
only. Design: [docs/architecture/frontend.md](../docs/architecture/frontend.md).
