# Changelog

## Unreleased

- Dashboard with full automation: `python3 agency.py serve` opens a
  local office dashboard (10 departments, 20 agents with live
  status and current task), prompt control with agent/pack
  selection, chat thread, files view, and stats for tasks,
  providers (key presence only), usage, and cache. Submitted
  prompts run automatically in a background worker through provider
  auto-switch, cache, and usage logging; research agents use the
  search/fetch flow. Ordinary work runs to Done with no manual step.
  Critical prompts (change code/files/repos/accounts,
  send/apply/publish/post, spend/pay, delete, share personal data)
  prepare a plan or draft only and stop at Waiting approval with
  Approve/Reject in the dashboard; approving records the decision
  and next step without the server executing the critical action
  itself. State persists in gitignored `.agency-dashboard.json`
  with atomic writes; results save under `outputs/` automatically.
  Localhost by default, no external CDN, JSON APIs under `/api/`.

## v0.1.0 — 2026-12-25

First usable release. Plain and generic by design: configured per
project, not per person, no pack enabled by default, Python 3
standard library only.

### Verified live

- Provider auto-switch across Groq and Gemini free tiers: when one
  provider failed, the next answered, and the reply named the
  provider and model that actually responded.
- Local model support for Ollama and LM Studio (keyless,
  OpenAI-compatible endpoints at the end of the provider order).
  Configured and unit-tested; live quality depends on your hardware
  and downloaded model.
- Web research: keyless search with backend fallback (DuckDuckGo
  Lite, then Brave Search, then DuckDuckGo HTML), page fetch and
  extraction in code, then an agent run over supplied sources only.
- Job-search pack run end to end: search, fetch attempts with
  blocked pages reported and skipped, agent result saved under
  `outputs/`, stopped at the human approval gate. Nothing was
  applied for, sent, or published.

### Included

- 10 departments, 20 contracted agent templates
  (`templates/core-library.md`, indexed in `templates/agents.json`).
  Each contract states role, boundaries, allowed tools, evidence
  rule, stop conditions, output shape, and a failure check.
- Addable/removable packs in `packs/`: `app-project`, `job-search`,
  and a `_template` for making your own. Enable or disable with
  `setup enable|disable`; delete the folder to remove a pack.
  A pack can declare a research workflow run with `pack run`.
- Provider auto-switch with classified failures: rate limits honour
  `Retry-After`, server errors retry once, config errors
  (400/401/403) fail loudly with no cooldown, unreachable local
  servers cool down briefly. Failure lists never include key values.
- Token saving on by default: compact contracts, small/large model
  tiers, output caps, per-tier temperature, input trimming that
  keeps links and head+tail, exact-match cache with TTL (6 hours
  for research agents, 7 days otherwise), `cache stats|clear`, and
  a usage report that separates provider-reported from estimated
  tokens and records failed attempts.
- Guardrails: operator input fenced as data, not instructions;
  contract placeholders filled with `--set` and unfilled ones halt
  the run; `--note` for must-haves and exclusions; empty, refusal,
  and truncated answers are never accepted or cached (truncation
  retries once with a doubled cap); answers citing URLs that were
  not supplied get a warning and are not cached; sending, applying,
  paying, deleting, or publishing always requires human approval.
- Fetch safety: https only (http only for localhost), no
  credentials in URLs, redirects re-validated, private/loopback/
  link-local hosts refused, content-type, timeout, and size caps.

### Known limits

- Free-tier caps and model names change; `config.json` defaults may
  need updating when a provider retires a model id.
- Search backends are unofficial and can block or change at any
  time. Results are leads; verify claims on official pages.
- Some sites block automated fetching. Blocked pages are skipped
  and reported, never reconstructed from imagination.
