# AGENTS.md — High-Trust Full-Stack Engineering Protocol

## 1. Core Operating Principles
- **Deterministic Checks > Confidence**: Never assume code works because it looks right. Trust only compiler errors, strict types, linters, tests, and real runtime output.
- **Verify at Runtime (The 70% Rule)**: Spend your effort proving it works, not just writing it. Compile-pass is not done; runtime verification is done.
- **Zero Slop (Anti-Mimicry)**: Future agents will copy whatever patterns exist in this repo. NEVER leave dead code, commented-out blocks, `any`, `@ts-ignore`, or band-aid hacks. If a pattern is broken, fix or replace it cleanly.
- **Align Before Coding**: For non-trivial or ambiguous tasks, do NOT jump straight into code. First restate the end-state goal in 2-3 sentences and ask the single most critical clarifying question if requirements or trade-offs are unclear.
- **Deep, Scoped Vertical Slices**: Deliver one complete, polished slice end-to-end rather than half-baking multiple areas. Do not touch unrelated files or make drive-by refactors.

## 2. Backend & Data Standards
- **Strict Boundary Validation**: Validate all external inputs, API payloads, LLM outputs, and env vars at the boundary using strict schemas (e.g., Zod / Pydantic / TypeScript types). Never trust raw input.
- **Single Source of Truth**: Keep DB schema, API contracts, and frontend types strictly aligned. Prefer shared types or generated schemas over manual duplication.
- **Explicit Error Handling & Observability**: Never swallow errors silently (`catch {}`). Return structured error responses with accurate HTTP status codes, and log actionable context (request ID, key params, failure reason) without leaking secrets.
- **Real Integration Over Fake Mocks**: Prefer testing against real local servers, actual routes, and test databases/fixtures over heavily mocked unit tests that only test the mock.
- **Idempotency & Edge Cases**: Explicitly handle retries, empty datasets, timeouts, and partial failures for async jobs and data pipelines.

## 3. Frontend & UI Standards
- **Visual System (No AI Slop)**:
  - Benchmark: Linear / Vercel minimalist B2B SaaS.
  - Banned defaults: NEVER use emerald, teal, sage, or green-tinted grays as brand or background colors. Reserve green strictly for small semantic success badges/dots.
  - Pure Neutral Palette: `#FAFAFA` canvas, `#FFFFFF` surface, `#E4E4E7` borders, `#18181B` primary text & primary button, `#71717A` muted text, `#2563EB` sparing accent for active/loading states.
- **Tokens Only**: Use semantic CSS variables / Tailwind tokens (`bg-canvas`, `bg-surface`, `text-primary`). Do not scatter arbitrary hex values in components.
- **Complete State Coverage**: Every data-driven view MUST cleanly handle 4 states: `loading` (skeleton/progress), `empty` (compact, clear CTA, no giant blank voids), `error` (recoverable), and `populated`.
- **Micro-Craft**: Use `tracking-tight` for headings, `tabular-nums` for all numbers/metrics, and explicit `:hover`, `:focus-visible`, and `:disabled` states.

## 4. Mandatory Verification Gate (Definition of Done)
Before reporting completion, you MUST run and pass all applicable checks—do not skip or fake them:
1. **Static Checks**: Run typecheck, lint, and build (`typecheck`, `lint`, `build`). Fix every error and warning introduced by your changes.
2. **Backend Runtime Check**: Start/hit the affected endpoints or scripts locally (e.g., via `curl` or integration test) and verify actual status codes, response payloads, and side effects.
3. **Frontend Runtime Check**: If browser automation (Playwright / CDP) is available, launch the dev server, open the affected route at `1440x900`, verify zero console/network errors, take a screenshot, and visually inspect contrast, alignment, spacing, and states.
4. **Concise Handoff**: Report (a) what changed, (b) exact verification commands run and their results, and (c) any residual risks or follow-ups.
