# github-workflow-dispatcher Web UI

React 19, TypeScript, Vite, and Tailwind CSS frontend for `github-workflow-dispatcher`.

- **Live Demo (mock data):** <https://github-workflow-dispatcher.vercel.app/>
- **Full setup, backend, Docker, and deployment guide:** see the root [README.md](../README.md).

## Local Development

Prerequisites: Node.js 24+ and npm.

```bash
cp .env.example .env
npm ci
npm run dev
```

Starts on <http://localhost:3000>. To run without a backend using built-in mock data, set `FAKE=true` in `.env` (or run `FAKE=true npm run dev`).

## Commands

| Command | Action |
|---|---|
| `npm run dev` | Start Vite dev server on port 3000 |
| `npm run build` | Type-check (`tsc -b`) and build production assets into `dist/` |
| `npm run lint` | Lint with `oxlint` |
| `npm test` | Run unit tests with `vitest` |
| `npm run preview` | Preview the production build locally |
