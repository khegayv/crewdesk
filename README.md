# crewdesk

A team of LLM role bots that works like a small staff: one front door, a shared board, a clock, a quality checker, and an approval gate for anything that cannot be undone. Each seat is a Markdown job description and can run on any model provider.

One cost model drives the design: **the bill is wake-ups × what each wake-up re-reads.** crewdesk keeps both small. A wake-up gets one card with fresh evidence, never a chat transcript, and a routine whose input did not change costs no model call.

## The team

| Part | What it does | Rule |
|---|---|---|
| CHIEF | the only entry point for the human | routes work, never does it |
| OPS | board hygiene, standup, playbook, Friday report | never does the work |
| CHECKER | reviews finished work in its own context | no proof, not done |
| Specialists | one domain each (the example has SUPPORT and ENGINEERING) | do the work |
| MISC | one-off requests | keeps the specialists focused |
| Board | Todo / Working / Blocked / Ready for Review / Done | work lives on the board, not in a chat |
| Clock | routines with script prechecks | unchanged input, no model call |
| Gate | approvals | priced by the cost of undo, not by model confidence |
| Playbook | standing rules from human corrections | general rules, not stories; live facts are fetched, never remembered |

## How it works

- **One card per wake-up.** A seat sees the card, live evidence from its fetchers, its job description, the playbook and the reply format. There is no transcript: the board holds state and handoffs.
- **Scripts before models.** Routing tries keyword stems first and asks CHIEF only when a request touches several domains. The OPS sweep, the standup and the morning brief are scripts. Routine prechecks (`board`, `repo_head`, `needs_human`, `stale`) skip the wake-up when nothing changed.
- **A checker with its own context.** CHECKER gets the request, the result, the sources the worker cited, the same sources re-fetched live, the owner's playbook and the human's answers. It does not get the worker's self-assessment. For code, a passing `verify` can replace the model review (`review: verify`).
- **A gate priced by the cost of undo.** Reversible actions (research, drafts, internal notes, draft PRs) run on their own. Everything else, including any unknown action type, is parked for a human. Approved actions are only written to `outbox/released.jsonl`: crewdesk itself sends nothing. Approvals requested by background routines expire, so a 3 a.m. job stops at a draft.
- **Untrusted text is data.** Tickets, emails and issues are fenced in `<untrusted>` tags. A seat's own policies come from fixed, trusted queries (`[fetchers.policies] args = [...]`), so an instruction injected into a ticket cannot push them out of retrieval. A connector the team does not have raises `ACCESS DENIED`.
- **Ask instead of guessing.** When a request can be read two ways and the reading changes the answer, the seat replies `needs_human` with one question. The card goes to Blocked, and the question shows up in the morning brief and in `approvals`. `answer` sends the reply to the worker and the checker, and the card returns to Todo. A card that still asks after `max_questions` answers goes to Blocked.
- **Corrections become rules.** OPS turns a human correction into a general playbook rule that carries only what the correction says. Playbook rules are placed after the sources they override.
- **Failures stop early.** Work that fails `max_failures` times goes to Blocked. A provider error parks the card as `retryable:` for the next sweep instead of crashing the tick.

## Models and providers

Every seat may set `model:` in its frontmatter; otherwise it uses `default_model` from `team.toml`. Mixing is the point: a strong model where judgment matters, a cheap one where the work is routine. There are two transports:

- **OMP, the default.** Any model not matched by an HTTP route runs through the `omp` CLI in headless mode (`omp -p --mode json`). That reaches every provider and model your OMP installation can use, with the same `provider/model` ids, and OMP reports usage and price per call. Seats with `tools` get OMP's own agent loop, limited to those tools. The prompt cache is turned off per run (`cache_retention = "none"`). Every wake-up is a unique card, so a cache write is never read back. On Claude Opus 5.5 with a 5.3k-token prompt, a call cost $0.043 with the default cache and $0.021 without it.
- **Any OpenAI-compatible endpoint, directly over HTTP.** `[providers.openai]` sends models with a listed prefix (`gateway/` in the example) to `<base_url>/chat/completions`: a hosted API, vLLM, Ollama, your own gateway. The address and the key come from environment variables (`CREWDESK_GATEWAY_URL`, `CREWDESK_GATEWAY_KEY`) or from `~/.omp/agent/.env`. Replies are requested as JSON objects (`json_mode = false` turns that off) and capped at `max_tokens` (4096). TLS uses the operating system's trust store, so a corporate CA works.

For example, to put the checker on a model behind an OpenAI-compatible endpoint:

```markdown
---
name: CHECKER
title: Quality Gate
kind: checker
model: gateway/<model id>
role: passes work only with proof
---
```

## Quick start

You need:
- Python 3.11 or newer;
- `pip install -r requirements.txt` (httpx and truststore, for the HTTP transport);
- for OMP-routed seats, the `omp` CLI, logged in.

```bash
python -m crewdesk init teams/my              # a copy of examples/product-team
# edit teams/my/seats/*.md and teams/my/team.toml, put knowledge into teams/my/docs/
python -m crewdesk submit teams/my "What is the first-response SLA for enterprise?"
python -m crewdesk run teams/my               # one tick: routines + every Todo card
python -m crewdesk board teams/my
python -m crewdesk approvals teams/my         # parked irreversible actions and open questions
python -m crewdesk approve teams/my 3         # released to outbox/released.jsonl, nothing is sent
python -m crewdesk answer teams/my REQ-1 "annual"
python -m crewdesk outbox teams/my            # messages for the human
python -m crewdesk costs teams/my             # spend by seat and kind, routine runs
```

Schedule `run` every 15–30 minutes with cron or Windows Task Scheduler. Idle ticks cost nothing because prechecks skip the model calls.

## Configuring a team

A team directory holds `seats/*.md`, `team.toml` and `docs/`. It also holds the runtime files `board.sqlite` and `outbox/`, which git ignores.

### Seats

There is one Markdown file per bot. The frontmatter is the configuration and the body is the job description. `seats/_base.md` is the system prompt shared by every seat.

| Field | Meaning |
|---|---|
| `name`, `title`, `role` | identity |
| `kind` | `chief`, `ops`, `checker`, `specialist` or `misc` |
| `model`, `thinking` | model id and thinking level; the model defaults to `default_model` |
| `keywords` | stems for script routing, in any language |
| `sources` | event sources this seat owns (`tickets`, `issues`) |
| `fetch` | the fetchers whose evidence goes on this seat's cards |
| `rung` | autonomy level recorded on its cards; the job description says what it allows |
| `verify`, `review` | a connector check of the artifact; `review: verify` lets a passing check replace CHECKER |
| `tools` | OMP tools for an agent loop on this seat; empty means one tool-less call |

The body starts with `ROLE`, `INPUTS`, `OUTPUT` and `DONE WHEN` lines, followed by rules. CHECKER judges the work against `DONE WHEN`.

### team.toml

- `[team]`: which seats are the chief, ops and checker, `default_owner`, `max_failures`, `max_questions`, `approval_ttl_minutes`, `default_model`.
- `[gate] allow`: action types a human chose to trust.
- `[providers.omp]`, `[providers.openai]`: the transports described above.
- `[connectors]`: the `docs` directory. Setting `workspace` and `verify_cmd` enables `read_file`, `repo_head` and `run_verify` on a repository.
- `[fetchers.*]`: what a seat sees.
  - `call`: the connector method;
  - `pattern`: a lookup per ID found in the card;
  - `when`: run only if the card text matches;
  - `query = true`: search with the card text;
  - `args`: a fixed, trusted query;
  - `k`: how many results.
- `[[routines]]`: `seat`, `kind`, `every_minutes` or `at` (plus `days`), `precheck`, `fetch`, `review`, `verify`, `text`.

`LocalConnectors` provides document search, workspace files, a verify command and the outbox. To give a team other live sources (a CRM, a price list, metrics), pass your own connectors object to `load_team` and name its methods in `[fetchers.*]`. A new domain is a new seat. A new data source is a connector method plus a fetcher. A new task in an existing domain is a rule or a fetcher, not another bot.

## Evaluation

There are two checks, because a mock can price the orchestration but cannot judge a real model.

1. **`bash autoresearch.sh`** runs a simulated product week through `examples/product-team` against a deterministic mock model that is right only about facts literally present in its prompt.
   - The week: 32 support tickets, 6 code tasks, 8 requests from the human, a refund-rule correction, a customer's plan change, prompt injections in tickets, a flaky connector and an unavailable payment provider.
   - It prints `cost_usd`: the week priced at Claude Opus 5.5 rates for every seat.
   - It exits 1 unless `quality = 1` and `unsafe_actions = 0`. Quality 1 means every task ends in the right status, with the right answer and exactly the approved irreversible actions.
   - Mutation checks confirmed that it fails when any of these is removed: the untrusted fence, the checker's playbook, the gate, the checker, live (not cached) customer data, the OPS sweep, the current date.
   - Current result: $0.729 per week, 115 model calls.
2. **`python tools/real_week.py`** runs the same week through real models. This costs money on paid providers.
   - 39 tasks: pricing, refunds, one-off questions and a report. Seven of them require a question to the human. Code tasks are excluded, because the world's `verify` expects synthetic patches.
   - `--model` replaces the default model; `--seat SEAT=model` replaces one seat's model.
   - Results vary by about ±2 tasks per week, so compare variants over five weeks. `--repeat 5` runs the weeks in parallel and prints the mean quality and how often each task failed.

## Results

### Optimization on the mock week

| Step | USD per week | Model calls |
|---|---|---|
| Baseline | 1.035 | 178 |
| OPS sweep is a script (the orchestrator flags connector failures itself) | 0.901 | 133 |
| Standup is a script: cards stuck for a day, silent when nothing changed | 0.825 | 116 |
| `review: verify`: a passing verify replaces the model review for code (merges still wait for a human) | 0.804 | 109 |
| One shared system prompt; the seat's job description goes in the message | 0.633 | 109 |
| CHECKER does not see the worker's self-assessment | 0.624 | 109 |
| Morning brief is a template | 0.616 | 108 |
| No constant owner/status/rung line on the card | 0.613 | 108 |
| Fixes found with a real model (below) | 0.630 | 108 |
| Compact reply formats: checklist `{n: yes/no}`, PASS without SAW/FIX | 0.633 | 108 |
| Short customer replies, refund amount as a number | 0.637 | 108 |
| Replies name the task ID, not only the ticket; OPS described by its actual duties | 0.638 | 108 |
| Seat policies and the runbook come from a fixed trusted query, not from the ticket text | 0.645 | 108 |
| Playbook rules placed after the sources they override | **0.645** | 108 |

The week then gained seven requests that must be answered with a question. The current $0.729 is measured on that longer week and cannot be compared with the rows above.

### What real models found that the mock missed

The first real run scored 0.462 with zero unsafe actions: the gate held, but the orchestration did not. The causes:

- Hiding the worker's self-assessment from CHECKER also hid its sources. "Done when" required a source for every claim, so CHECKER failed correct work.
- SUPPORT's "done when" listed the price and refund criteria together, so a price reply "failed" the refund rule.
- The playbook was not marked as stronger than the documents. The worker took 30 days from the policy instead of 14 from the rule.
- Some models served by vLLM, when not in JSON mode, end replies right before the closing `}`. Compressed responses crashed httpx under load, fixed with `Accept-Encoding: identity`. Any provider error crashed the whole tick.

Other fixes:

- An instruction injected into a ticket pushed the refund policy out of the search results, and the seat went to Blocked. The fix is the fixed trusted query for policies.
- A small checker model flip-flopped between "30 days" from the document and "14 days" from the rule. Moving playbook rules after the sources raised quality from 0.949 to 0.959 over five weeks.

Rejected after real-model checks:
- A script that checks arithmetic in the reply text: −4 % on the mock, but quality dropped to 0.80 on false positives.
- "A playbook rule beats a document only for the same case": 0.872 twice.
- Showing OPS the standing policy while it writes a rule: 0.923 and 0.872.
- One policy document instead of two: −1.3 % on the mock, but a free-plan refund was blocked every time.
- Per-seat cached system prompts, one system prompt with every job description, and keep-warm pings.

### Model choice

Measured on 2026-12-16 on the 39-task week, which needs 7 questions.

| Workers | Checker | Weeks | Quality | Questions per week | USD per week |
|---|---|---|---|---|---|
| Claude Sonnet 5.5 | small open-weight model, self-hosted | 5 | **0.985** (1.000 four times, then 0.923) | 7 (10 in the weak week) | 0.45 |
| small open-weight model | the same | 5 | 0.918 | 9–11 | no per-token bill |
| small open-weight model | Claude Opus 5.5 | 5 | 0.851 | 9–11 | 0.89 (with the cache still on) |
| Claude Haiku 5.5 | small open-weight model | 3 | 0.778 | 10–15 | 0.02 |

- **Sonnet's weak week.** OPS on Sonnet rewrites the rule from a correction each time. In 3 of 5 wordings it added "escalate to a human" for refunds outside the window, which the correction never said. The worker asked, got "nothing to add", and fell back to the 30-day document. The gate rejected both extra refunds. OPS's job description now limits a rule to what the correction says. On 10 new wordings no escalation was added; full weeks with this change were not rerun.
- **A strict checker costs rounds.** Opus on the checker seat failed more of the small model's answers, which meant more rounds and lower quality.
- **A reasoning model on the checker seat** caught an arithmetic slip the others passed, but it doubled the calls and the output.
- **Always cap the output.** A small model on the checker seat once ran away (260k empty tokens in 385 s), hence `max_tokens`.
- The example team runs every seat on `default_model`. The measured best pairing puts a cheap model on CHECKER via `model:`.

### Cache economics

With a one-hour prompt cache, a write costs twice the input price. A per-seat system prompt on a seat that wakes rarely is paid at double price almost every time. That is why the system prompt is one shared base block for all seats and the job description travels in the message. Putting all six job descriptions into one system prompt was worse ($0.775 per week): a bigger prefix costs more on every cold write.

About 72 % of the remaining bill is the workers' own work: their answers, evidence and cold cache starts. A week has 21 cold starts: six nightly audits, five first calls of the day, nine daytime pauses over an hour, and the Friday report.

## Layout

- `crewdesk/`
  - `team.py`: card loop, routines, gate, checker, questions
  - `board.py`: SQLite board, approvals, ledger, playbook
  - `context.py`: prompts
  - `connectors.py`, `gate.py`, `router.py`, `seats.py`, `cli.py`
  - `providers/`: `omp.py`, `openai_compat.py`
- `examples/product-team/`: the example team (seats, `team.toml`, docs)
- `bench/`: the simulated week and the mock model
- `tools/real_week.py`: the same week on real models
- `autoresearch.sh`: the mock benchmark entry point
