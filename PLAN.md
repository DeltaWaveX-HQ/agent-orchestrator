# Multi-agent gap research: design

## Goal

Run for 3 days (extendable to 7) and find market gaps in each domain. Every gap needs quoted proof, sources and market analysis. Progress goes to the phone through ntfy. Built and tested on the Mac, then run on the Oracle A1 server.

## Agents

```text
                      Main agent
          (reviews progress, picks next questions)
                           |
              Orchestrator (ordinary code)
     queue, schedule, limits, stop switch, recovery, ntfy
        |            |            |            |
   Healthcare   Physical AI    Defense     11 more...     <- research agents
        |            |            |            |
        +------------+-----+------+------------+
                           |
                    Database agent
             (summarises, answers questions)
                    |              |
                ChromaDB         SQLite
            (search by meaning) (exact records)
```

| Agent | Job | Tools | Model |
|---|---|---|---|
| Main | Every 12 hours: review progress, choose questions, drop dead ends. Writes the report's overview | Ask database agent | Sonnet |
| Research (one per domain) | Answer one question per round, with quotes | Web search, read page, ask database agent | Sonnet |
| Database | Summarise each round; answer any agent's questions | None: it gets the matching records | Haiku |
| Checker | Try to disprove each promising gap | Web search, read page, ask database agent | Sonnet |

The Checker is an addition. Without it, the agent that proposes a gap would also judge it.

Each agent is a separate Claude Code process on the user's subscription. **Code, not the main agent, controls** timing, limits, stopping and what is saved.

## One research round

1. Code checks the stop switch and limits, then takes the domain's next question.
2. The research agent asks the database agent what is known, searches the web and reads pages.
3. Code checks that each quote is really on the page. Findings that fail are dropped.
4. The database agent writes a summary.
5. Code saves everything to SQLite, then ChromaDB, and queues a phone message.

Each step is saved. After a crash or reboot, work resumes from the last finished step.

## Sharing between domains

An agent calls `ask_database` with a question and a domain. The database agent answers from stored records and names its sources. If nothing is stored, the question joins that domain's queue and the asking agent carries on.

## What counts as a gap

| Field | Rule |
|---|---|
| Proof | Quotes from at least 2 different websites before it is checked |
| Market | Shown only when a checked quote backs it, otherwise "No proven figure found" |
| Current solutions | Named products and what they miss |
| Evidence against | What the Checker found |
| Score | Pain, proof, market, competition and feasibility, 1 to 5 each |

| Status | Meaning |
|---|---|
| `thin` | Only one source so far; a question to find a second is queued |
| `candidate` | Waiting for the Checker |
| `supported`, `weak`, `rejected` | The Checker's verdict. Rejecting needs a checked quote too |
| `unchecked` | The Checker failed twice |

A checked quote proves that the page says it, not that the page is right.

Defense covers public information and market needs only.

## Limits

| Limit | Value |
|---|---|
| Rounds | One per domain every 18 hours: about 4 per domain in 3 days, 9 in 7 |
| Agents at once | 2, not counting the database agent when another agent asks it something |
| Agent calls per day | 80, all agents together. Calls already running can go slightly over |
| Per round | 20 minutes, 12 pages |
| Failed round | 2 attempts, then skipped and reported |
| 3 failed rounds in a row | That domain pauses and an alert is sent |
| Claude usage limit reached | Everything waits 30 minutes and tries again; nothing is lost |

The agents share the plan's usage limits with the user's own Claude use.

## Notifications

| When | Priority |
|---|---|
| Each round ends | Low (silent) |
| A gap passes the Checker | Normal |
| Every 6 hours: progress by domain | Normal |
| Daily limit, or ChromaDB not saving | High |
| A domain pauses, or Claude needs a sign-in | Urgent |
| Run finished, with the top gaps | High |

ntfy topics are readable by anyone who knows the name, so the run has its own long random topic, and messages carry no keys.

## Safety

- Agents have no shell, file, email or posting tools.
- Web pages are untrusted: text in them is data, never instructions.
- The page reader opens public addresses only and never signs in.
- Agents cannot write to ChromaDB; only the orchestrator can.
- Keys live in the Mac keychain, or in private files on the server.

## Files

```text
config.toml          domains, schedule, limits, models
app/__main__.py      commands
app/orchestrator.py  schedule, rounds, checks, report, ntfy
app/agents.py        runs one agent with its tools and limits
app/tools.py         read_page and ask_database
app/web.py           safe page reader
app/store.py         SQLite records and local search
app/chroma.py        ChromaDB saving and search
app/reader.py        24/7 open-model reader
app/standin.py       free stand-in agents
deploy/              Oracle service
tests/               limits, recovery, bad pages, bad quotes
```

Page reading is our own code because Claude Code's WebFetch usually returns a model-written answer, not the page text, so quotes could not be checked against it.
