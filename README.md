# Agent orchestrator

Finds market gaps with quoted proof, one research agent per domain, running for days on a Claude subscription through Claude Code, with a free open model collecting quotes day and night. No Claude API key is used. The design rules are in [PLAN.md](PLAN.md).

## How it works

A team of AI agents researches 14 domains and looks for market gaps. Ordinary Python code runs the team: it decides who works, checks their proof and saves the results. The agents only do the thinking.

### How it is wired

```mermaid
flowchart TD
    C["config.toml<br/>domains, limits, schedule"] --> O
    O["Orchestrator<br/>plain Python, always on"]
    O -->|starts| M["Main agent<br/>picks the next questions"]
    O -->|starts| R["Research agents<br/>one per domain"]
    O -->|starts| K["Checker<br/>tries to disprove gaps"]
    O -->|starts| D["Database agent<br/>summarises and answers"]
    R -->|search and read| W["Public web"]
    K -->|search and read| W
    R -->|ask_database| D
    K -->|ask_database| D
    M -->|ask_database| D
    O -->|saves first| S[("SQLite<br/>exact records")]
    S -->|copied to| P[("ChromaDB<br/>search by meaning")]
    P -->|matching records| D
    Q["24/7 reader<br/>Qwen 4B, open model"] -->|"notes, not reviewed"| S
    Q -->|search and read| W
    S -->|notes to judge| R
    O -->|updates| N["ntfy<br/>your phone"]
    O -->|writes| F["final.md<br/>report"]
```

Each agent is a separate Claude Code process that starts, does one job and exits. At most two run at once, plus any database agent they ask. Agents never talk to each other directly: they share knowledge through the database agent.

### The main orchestrator

The orchestrator is the program that runs everything (`app/orchestrator.py`). It is ordinary code, not an AI, so an agent cannot talk it out of a limit. It checks every few seconds and:

- **Starts agents** when a domain's next round is due, two at a time, longest wait first.
- **Enforces limits** on daily calls, time per agent and pages per round.
- **Checks proof** by comparing every quote with the page it came from.
- **Saves everything** to SQLite, then ChromaDB.
- **Recovers** after a crash, restart or Claude usage limit.
- **Reports** to your phone, and writes the final report when the run ends.

The **main agent** is different: it is the AI team lead. Every 12 hours it reviews progress and suggests what each domain should research next. The orchestrator decides whether and when those questions run.

### The research agents and their domains

There are 14 research agents, one for each domain:

| Domain | What its agent researches |
|---|---|
| **Healthcare** | Hospitals, clinics, diagnostics, patient care, health administration and health data. |
| **Physical AI** | Robots, drones, autonomous machines, and the sensors, data and software they need in the real world. |
| **Defense** | Public information on defense business needs: procurement, logistics, maintenance, training and cybersecurity. Never weapon design, targeting or classified material. |
| **Service sector** | Service businesses: hospitality, home services, logistics, professional services and customer support. |
| **Climate** | Climate tech: emissions measurement, energy, carbon markets, climate risk, adaptation and reporting rules. |
| **Law** | Law firms, in-house legal teams, courts, compliance and access to justice. |
| **Agriculture** | Farming, livestock, food supply, farm finance and rural services. |
| **Media** | News, film, music, publishing, creators, advertising and content rights. |
| **Space** | Commercial and civil space: satellites, launch, ground systems, Earth observation data and space safety. Never weapons. |
| **Logistics** | Freight, warehousing, last-mile delivery, ports, customs and supply chain visibility. |
| **Enterprise and SaaS** | Business software: AI adoption, integration, security, data, finance, HR and IT operations. |
| **Edtech** | Schools, universities, workforce training, tutoring, assessment and education administration. |
| **Manufacturing** | Factories: quality, maintenance, planning, skills, safety and supplier management. |
| **Fintech** | Banking, lending, payments, insurance, fraud, compliance and financial AI governance. Market needs only, never investment advice. |

Each domain gets one round every 18 hours. To add or change one, edit its `[domains.x]` block in [config.toml](config.toml).

### All agent types

| Agent | Job | Can use | Model |
|---|---|---|---|
| Main | Reviews progress and picks questions; writes the report's opening | Ask the database agent | Sonnet |
| Research, one per domain | Answers one question with quoted proof and suggests gaps | Web search, page reader, database agent | Sonnet |
| Checker | Tries to prove each gap wrong and scores it | Web search, page reader, database agent | Sonnet |
| Database | Summarises each round and answers other agents | Only the records it is given | Haiku |

### The 24/7 reader

Claude works in short bursts. The reader fills the time between them: an open model, Qwen3.5-4B, that runs on the server itself with no fees and no limits. **It collects, Claude judges.**

1. It takes the question Claude will need soonest and searches the web with SearXNG.
2. It reads up to five pages per question, about 12 an hour, and copies out claims with exact quotes.
3. Code deletes every quote that is not on the page. The rest are saved as notes, marked not reviewed.
4. When Claude starts that question, it gets up to 20 notes. A note becomes evidence only if Claude uses it in a finding; the others are dropped.
5. When nothing is left to read, it suggests new questions, which come last in the queue.

The model has no tools and cannot score or approve anything. In our test about 1 in 7 of its claims said more than the quote proved, which is why Claude checks every note. It runs at the lowest priority, so the other agents always go first, and it keeps collecting after a run ends until you switch it off.

### One research round

```mermaid
flowchart TD
    A["1. Take the domain's next question"] --> B["2. Research agent checks what is known and the reader's notes,<br/>then searches and reads pages"]
    B --> C{"3. Is each quote<br/>really on the page?"}
    C -->|no| X["Finding is dropped"]
    C -->|yes| E["4. Database agent writes a summary"]
    E --> G["5. Save findings, gaps and follow-up questions"]
    G --> H["Copy to ChromaDB and message your phone"]
```

Step 3 is done by code, not by an agent, so an invented quote cannot get through. It proves that the page says it, not that the page is right.

### How a gap is judged

```mermaid
flowchart TD
    A["New gap"] --> B{"Quotes from 2 or more<br/>different websites?"}
    B -->|no| T["thin"]
    T -->|"a question to find more proof is queued"| B
    B -->|yes| C["candidate"]
    C --> K["Checker looks for evidence against it"]
    K --> S["supported"]
    K --> W["weak"]
    K --> J["rejected"]
```

The Checker gives 1 to 5 points each for pain, proof, market, competition and feasibility, so the top score is 25. It can only reject a gap with a checked quote of its own. A market size appears in the report only if a checked quote backs it.

### Where questions come from

Each domain has its own queue. The next question is taken in this order:

1. Chosen by the main agent.
2. Asked by another domain that found nothing stored.
3. Finding a second source for a thin gap.
4. Starting questions from `config.toml` and follow-ups from earlier rounds.
5. Suggested by the reader.

### How domains share knowledge

Say the Healthcare agent needs to know about hospital robots:

1. It calls `ask_database` with the question and the domain `physical-ai`.
2. Code finds the closest records in ChromaDB, and the database agent answers from them with sources.
3. If nothing is stored, the question joins the Physical AI queue and the Healthcare agent carries on.

### Where things are stored

| Place | What it holds |
|---|---|
| SQLite, `data/orchestrator.db` | Everything: questions, rounds, pages read, notes, findings, gaps, calls and messages |
| ChromaDB, `data/chroma` | A searchable copy: `records` (findings, summaries and gaps) and `notes` (collected, not reviewed) |
| `data/reports/final.md` | The report |

Records are saved in SQLite first. If ChromaDB is down, they wait there and are added later, and searches match words in SQLite instead.

### When something goes wrong

| Problem | What happens |
|---|---|
| Crash or restart | Each finished step is saved, so the round continues from the next one |
| Claude usage limit | All agents wait 30 minutes and try again |
| Daily limit of 80 agent calls | Agents continue after midnight |
| A round fails twice | It is skipped and reported |
| A domain fails 3 rounds in a row | That domain pauses and you get an urgent message |
| ntfy cannot be reached | Messages are kept and sent later |
| The open model or web search stops answering | The reader keeps trying, and tells you after an hour |

### Safety

- Agents have no shell, file, email or posting tools.
- Text on web pages is treated as data, never as instructions.
- The page reader opens public websites only, never private or local addresses.
- ChromaDB, the open model and the search tool only accept connections from the server itself. Claude's agents reach ChromaDB only through the database agent.
- Search engines see the search words, so questions should never contain personal details.

### Which file does what

| File | Job |
|---|---|
| `config.toml` | Domains, limits, schedule and models |
| `app/__main__.py` | The commands and the live screen |
| `app/orchestrator.py` | The clock, rounds, quote checks, report and phone messages |
| `app/agents.py` | Agent instructions; starts, limits and stops each one |
| `app/tools.py` | The two tools agents get: `read_page` and `ask_database` |
| `app/web.py` | The safe page reader |
| `app/store.py` | SQLite records and word search |
| `app/reader.py` | The 24/7 reader: finds pages, collects notes, hands them to Claude |
| `app/dashboard.py`, `app/dashboard.html` | The web page and the small read-only server behind it |
| `app/health.py` | Measures the server's processor, memory, disk, network and programs for the website's Server page |
| `app/website.py` | Sends data to the public website and starts agents that an approver accepted |
| `app/chroma.py` | Saving to and searching ChromaDB, and the small service that holds it |
| `app/update.py` | The server update: review, tests, install and undo |
| `app/standin.py` | Free pretend agents for tests |
| `deploy/` | Keeps the seven services running on a Linux server |

## Quick start

You need Python 3.12 or newer and Claude Code, installed and signed in.

```bash
python3 -m app topic
```

```bash
python3 -m app start
```

```bash
python3 -m app serve
```

The first shows a private topic to add in the ntfy app, the second begins a run, and the third does the work. Leave `serve` running and open a second terminal to watch:

```bash
python3 -m app watch
```

To keep it running on a Linux server, put the project in `~/agent-orchestrator`, copy `deploy/orchestrator.service` to `~/.config/systemd/user/`, then:

```bash
systemctl --user daemon-reload && systemctl --user enable --now orchestrator && loginctl enable-linger
```

## Commands

Run these from this folder:

| Command | What it does |
|---|---|
| `python3 -m app start` | Begin a run (3 days; change with `--days 7`) |
| `python3 -m app serve` | Run the orchestrator. Research only happens while this is on |
| `python3 -m app watch` | Live screen: which agent is doing what |
| `python3 -m app web` | Run the web page at `http://localhost:18200` |
| `python3 -m app website` | Keep the public website up to date and start approved agents |
| `python3 -m app notes` | Show the newest notes from the reader |
| `python3 -m app reader off` | Pause the reader after its current page; `on` continues |
| `python3 -m app status` | Show progress |
| `python3 -m app round` | Run one extra round in every domain now, with about 5 extra calls per domain allowed today |
| `python3 -m app update` | On a server: review and install the newest version from GitHub |
| `python3 -m app stop` | Stop all agents within a few seconds |
| `python3 -m app resume` | Continue after a stop |
| `python3 -m app resume defense` | Unpause one domain |
| `python3 -m app extend 4` | Add 4 days, also after the run has finished |
| `python3 -m app report` | Write `data/reports/final.md` now |
| `python3 -m app topic` | Create and show the private ntfy topic |
| `python3 -m app chroma` | Add any missing records to ChromaDB and show how many it holds |

The orchestrator needs no other Python packages. Without the reader and ChromaDB it still works: set `on = false` under `[reader]` and `[chroma]`, and search then matches words instead of meaning.

## The web page

It shows everything on one screen and refreshes by itself:

- **Claude:** what each agent is doing, a countdown to its next start and why, and calls used today.
- **Qwen:** the page and question it is on, tokens per second, pages read each hour, and notes kept or dropped by Claude.
- **Domains:** pages read by each model, findings, and how Claude judged every gap.
- **Details:** each judgment with its score, the case against it and its quotes, plus rounds, notes and pages.

On a server, copy `deploy/dashboard.service` to `~/.config/systemd/user/`, then:

```bash
systemctl --user daemon-reload && systemctl --user enable --now dashboard
```

The page has no password, so it only answers on the server itself. To see it from your computer, leave this running and open `http://localhost:18200`:

```bash
ssh -N -L 18200:127.0.0.1:18200 user@your-server
```

It only reads: nothing on the page can start, stop or change an agent.

## The public website and new agents

[ajju1501.github.io/research-agents](https://ajju1501.github.io/research-agents/) shows the same information to everybody, with a 3D map and a page about the server. GitHub hosts it, and the server sends it fresh data every 5 minutes. **Anyone with the link can read everything on it, including the gaps.**

Friends can create an agent there:

1. The form opens a GitHub issue in [research-agents](https://github.com/ajju1501/research-agents) with the answers filled in.
2. The approvers get a phone message.
3. When someone in `approvers` replies `approve`, the agent starts within about 5 minutes. `reject` refuses it, and `stop` switches a running one off.

Replies from anybody else are ignored. If a request is edited after a reply, that reply no longer counts. A new agent only gets a name, a scope and questions, so it has the same limits and tools as the others. At most 10 can be added.

To add an approver, put their GitHub name in `approvers` under `[website]` in `config.toml`. Only the owner of the website's repository should be able to write to it, because anybody who can write there can edit other people's replies.

On a server this needs `deploy/website.service`, a deploy key for the website's repository in `data/website_key`, and GitHub's own keys in `data/website_hosts`.

## ChromaDB and the reader on a server

These live in `~/reader`, next to the project:

| What | Where |
|---|---|
| llama.cpp for ARM Linux | `~/reader/llama` |
| `Qwen3.5-4B-Q4_0.gguf` (2.6 GB) | `~/reader/models` |
| ChromaDB, in its own Python environment | `~/reader/vectors-env` |
| SearXNG and its Python environment | `~/reader/searxng`, `~/reader/search-env` |
| `deploy/search.yml`, with your own secret key | `~/reader/search.yml` |

Install ChromaDB with an older `tokenizers`, because it does not work with version 1:

```bash
uv pip install --python ~/reader/vectors-env/bin/python "chromadb==1.5.9" "tokenizers<1"
```

Copy the service files from `deploy/` to `~/.config/systemd/user/`, then:

```bash
systemctl --user daemon-reload && systemctl --user enable --now chroma reader-search reader-model reader
```

Together they use about 3.5 GB of memory.

## Changing things

Edit [config.toml](config.toml), then restart `serve`. To add a domain, copy a `[domains.x]` block. This also works during a run: the new domain starts with its own questions after the restart.

## Updating the server

Pushing to GitHub never changes the server. Someone with access to it has to run:

```bash
cd ~/agent-orchestrator && python3 -m app update
```

1. It shows who changed what, and every changed line.
2. It waits for you to type `yes`. Anything else cancels.
3. It runs the new version's tests, and opens a copy of your data with it. If either fails, nothing is installed.
4. It lets working agents finish, then installs the new version and restarts.
5. If the new version does not start and stay up, the old version and its data come back.

Read the changes before you say yes: the tests are part of the new version, so they show that it works, not that it is safe. Pushed code runs with your Claude login.

A new domain only needs a `[domains.x]` block in `config.toml`. A new type of agent needs code in `app/agents.py` and `app/orchestrator.py`.

## Rehearse for free

Set `runner = "standin"` in a copy of the config, and point `ORCH_CONFIG` and `ORCH_HOME` at the copy and an empty folder. All results are then invented.

## Tests

```bash
uv run pytest -q -n 6
```

## Your data

`data/` holds the database, reports, ntfy topic and any key files. It is never saved to git. Copy that folder to back everything up.
