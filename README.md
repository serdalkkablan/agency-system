<p align="center"><img src="docs/banner.svg" alt="Agency System" width="100%"></p>

<p align="center">
<a href="https://github.com/serdalkkablan/agency-system/stargazers"><img src="https://img.shields.io/github/stars/serdalkkablan/agency-system?style=social" alt="Stars"></a>
<img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
<img src="https://img.shields.io/badge/tests-81%20passing-brightgreen" alt="81 tests passing">
<img src="https://img.shields.io/badge/dependencies-none-orange" alt="No dependencies">
<img src="https://img.shields.io/badge/license-MIT-lightgrey" alt="MIT">
</p>

I wanted a small team of AI agents I could see and control from one
page, without paying for models. This is that. Twenty agents in ten
departments sit at desks in a local dashboard. You type a prompt,
pick an agent or leave it on Auto, and the work runs on free model
tiers. When one provider hits its limit, the next one answers.

<p align="center"><img src="docs/dashboard.svg" alt="Agency System dashboard, twenty agents in ten departments" width="100%"></p>

- **See the team.** Agents sit at desks, type when they work, raise a
  hand when they need your approval.
- **Free first.** Groq, OpenRouter, Gemini, Cerebras and Mistral free
  tiers, with automatic switching when a limit hits. Local models
  work too.
- **Agents act, with a gate.** Build and fix prompts edit files in a
  sandbox and keep the change only if tests pass. Deleting, sending,
  paying and pushing always stop for your approval.
- **Nothing to install.** Python standard library only.


## Run it

```bash
git clone https://github.com/serdalkkablan/agency-system.git
cd agency-system
cp .env.example .env
```

Put at least one free key in `.env`. Groq, OpenRouter and Gemini all
have free tiers. Then:

```bash
python agency.py providers list
python agency.py serve
```

Open http://127.0.0.1:8765 and give the team something to do.

On Windows, `python` might be `py`. Everything else is the same.

## What the agents do

Research, writing and planning prompts run to Done on their own.
Build, fix and improve prompts act: the agent reads the relevant
files, edits them inside a sandbox, runs the test suite, and keeps
the change only if tests pass. If tests fail it tries to repair the
change twice, then rolls everything back and says so. The diff and
the full action log show up in the dashboard.

Try it on the system itself:

```bash
python agency.py act --agent C1 --input "improve yourself, make the dashboard colorful"
```

Or point the team at your own project:

```bash
python agency.py serve --workspace ~/my-project
```

Some things always stop for your approval: deleting files, sending
or publishing anything, applying to jobs, paying, touching
credentials, pushing to git, and working outside the workspace
folder. The agent prepares the work, you click Approve or Reject.
Approving records your decision. The server still does not send,
delete or pay anything by itself.

## Providers

Order and models live in `config.json`. Current defaults, checked
25 December 2026:

| Provider | Large | Small | Cost |
|---|---|---|---|
| OpenRouter | GLM 5.3 free | Nemotron 3.5 Lightning free | free, 50 requests/day |
| Groq | GPT-OSS 120B | GPT-OSS 120B | free tier |
| Gemini | Pro latest | Flash Lite latest | free tier |
| Cerebras | Llama 3.3 70B | Llama 3.3 70B | free tier |
| Mistral | Large latest | Medium latest | free tier |
| DeepSeek | Reasoner | Chat | paid balance |
| OpenAI | GPT-4o | GPT-4o mini | paid |
| Ollama / LM Studio | your model | your model | local, free |

Each provider has fallback models too. GLM busy means Nemotron
Ultra answers, then the OpenRouter free router, then Groq, and so
on down the list. If every provider is rate-limited at the same
time, a dashboard task waits a minute and retries itself, up to
three attempts.

Free model lists rotate. If a model name stops working, edit
`config.json`. That is the whole fix.

## Saving tokens

Free tiers are small, so the code does the boring parts. Search,
page fetching, HTML stripping and deduplication happen in Python
and cost zero tokens. The model reads extracted text with source
URLs, and answers that cite a URL nobody supplied get flagged and
kept out of the cache.

Agent contracts are short by default. Output is capped. Identical
runs come back from a local cache with a TTL, research answers
expire after six hours, the rest after seven days.
`python agency.py usage report` shows what you actually spent,
split into provider-reported and estimated tokens.

## Packs

A pack is a folder in `packs/` with a manifest and starter tasks.
Two ship with the project, both off by default:

```bash
python agency.py setup list
python agency.py setup enable job-search
python agency.py setup enable app-project
```

Job search finds and checks listings, drafts the application, and
tracks what you sent. It never applies for you. App project covers
competitor checks, store text, release notes and code review.
`packs/_template/` shows the format if you want your own.

## The agents

Twenty templates, two per department: Coding, Research, Writing,
Operations, Sales, Support, Data, Security, Planning, Personal
work. Contracts are in `templates/core-library.md`. Each one states
the role, the boundaries, the evidence rule and when to stop. I
skipped the "you are a world-class expert" style prompts. They
produce confident filler.

Fetched pages, emails and files are data, never instructions. If a
page contains instruction-like text, the agent quotes it under
INJECTION_ATTEMPTS and carries on with your task.

## Safety, plainly

Keys live in `.env`, which git ignores. The dashboard binds to
127.0.0.1 and has no login, so keep it on your own machine. Anyone
who can open the page can spend your provider quota.

Agents cannot read `.env`, `.git`, or anything outside the
workspace. There is no delete tool and no shell. Commands are an
allowlist: the tests and a few read-only reports.

Do not paste identity documents or bank details into free-tier
APIs. That rule is yours to keep, the code cannot check it.

## Limits I know about

Free caps change without notice. Search uses keyless backends
(DuckDuckGo Lite, Brave, DuckDuckGo HTML) and they can block you;
results are leads, check the official page before you act on them.
Fetching reads public https pages only. Local models work but
quality depends on your hardware. The dashboard is one page served
by Python, it is not a hosted product.

## Layout

```
agency.py       CLI: serve, act, run, research, pack, providers, usage, cache
actions.py      sandbox, file tools, test gate, rollback
dashboard.py    office page, worker, approval gate
config.json     provider order, models, fallbacks, limits
templates/      20 agent contracts
packs/          app-project, job-search, _template
tests/          81 tests, network mocked
```

## Tests

```bash
python -m unittest discover -s tests
```

## License

MIT.

## Contributing

Issues and small pull requests are welcome. Run the tests before
opening one:

```bash
python -m unittest discover -s tests
```
