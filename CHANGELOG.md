# Changelog

## Unreleased

- Dashboard office floor: agents are people at desks (varied skin/hair, department-colour shirts, monitor, name plate, status bubbles and animations: typing, coffee, raised hand, check, warning) in colourful department rooms with windows, plants and rugs. Action prompt now demands substantial complete changes for visual/improve/build requests, not one-line token edits.

- Provider resilience after a live all-providers-busy failure
  (OpenRouter 429, Groq empty, Gemini 429, OpenAI 429): per-provider
  model fallback chains in `config.json` (`model_fallbacks` per
  tier; OpenRouter large GLM 5.3 free -> Nemotron 3 Ultra free ->
  `openrouter/free`, small Nemotron Lightning free -> Gemma 4 31B
  free -> `openrouter/free`; Groq 120B -> 20B; Gemini Pro -> Flash
  -> Flash Lite). On 429/empty/5xx/timeout or a retired-model
  config error (400/404) the next model on the same key is tried
  before switching provider, and the model that answered is
  recorded; 401/403 auth stops the provider without looping the
  chain. Empty answers retry once on the same model first. A
  dashboard task that fails only with rate-limit/empty/timeout is
  requeued with `retry_at` +60s, up to 3 attempts, with a waiting
  message, then fails honestly; scheduled retries bypass the
  provider cooldown bench. CLI `run`/`act` print a retry suggestion
  instead of sleeping.

- Bigger default models everywhere: OpenRouter first with GLM 5.3 free (large) and Nemotron 3.5 Lightning free (small), Groq 120B both tiers, Gemini Pro latest (large), Cerebras 70B, Mistral Large/Medium, DeepSeek Reasoner, OpenAI GPT-4o (large).

- Action context hard-capped after a live Groq HTTP 413: total
  action prompt about 9,000 chars, context is a file list plus
  per-file keyword snippets with line numbers (never whole large
  files), output capped at 2,048 tokens. Models may first return
  only `list_files`/`read_file` actions and get the results fed
  back before editing. HTTP 413 is classified context-too-large
  (no provider cooldown) with one automatic retry at half context.

- Agents act: build/fix/improve/create/edit prompts (dashboard or
  `python3 agency.py act --agent C1 --input "..."`) run through a
  sandboxed action executor (`actions.py`) instead of returning a
  plan table. The model gets code-selected file contents and must
  reply with structured JSON actions (`list_files`, `read_file`,
  `write_file`, `edit_file`, `run_tests`, allowlisted
  `run_command`); code validates every action, applies changes with
  backups, runs the tests automatically, repairs up to 2 rounds on
  failure, and rolls everything back if tests still fail. Diff and
  action log are reported per task and shown in the dashboard.
  Sandbox: workspace root only (default this folder for
  self-improvement, `--workspace` on `serve`/`act` for your
  project); traversal, symlink escapes, `.env`, `.git`, state/cache
  files, and key/secret files are rejected; no delete tool, no
  shell. Approval boundary unchanged for critical work: deleting,
  sending/applying/publishing/posting externally, paying,
  credentials/accounts, git push, and anything outside the
  workspace root prepare only and wait for Approve/Reject.
  Dashboard redesigned colorful: gradient header and stat cards,
  per-department room/avatar colours, brighter status pills, still
  readable contrast and mobile usable.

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

## Unreleased

- README banner, badges and a short feature list.
