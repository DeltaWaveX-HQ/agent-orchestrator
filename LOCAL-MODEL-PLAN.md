# Plan: an open model on our server

Status: step 1 finished on 25 December 2026. **We chose Qwen3.5-4B.** The reader went live the same
day, running day and night instead of only while Claude is idle. The PDF report (step 2) is not built yet.

## The idea

Run Qwen3.5-4B on our own server as a **reader**. It collects quotes from web pages while Claude is
idle or at its limit. Claude then judges what was collected. **The open model collects, Claude judges.**

## Is it feasible?

Yes for slow background reading. No for replacing Claude.

| Need | Our server | Result |
|---|---|---|
| Memory | 11.6 GB, about 10.5 GB available | At least 5.2 GB stayed free with the 4B working |
| Disk | 89 GB free | The model file is 2.6 GB |
| Processor | 2 ARM cores, no graphics card | Works, but slowly |
| Software | Ubuntu 24.04, ARM | llama.cpp publishes a ready-made build |
| Licence | Apache 2.0 | Commercial use allowed |

## Test results

Measured on our server on 25 December 2026, on pages Claude had already read. Bold means it missed the target.

| Check | Needed | Qwen3.5-4B | Qwen3.5-9B | LFM2.5-8B-A1B |
|---|---|---|---|---|
| Pages tested | | 30 | 30 | 10 |
| Right format | 95% | 100% | 100% | 100% |
| Quotes really on the page | 80% | 80% (120 of 150) | 85% (127 of 150) | **68%** (34 of 50) |
| Claude's facts it also found | 60% | 65% (34 of 52) | 62% (32 of 52) | **44%** (7 of 16) |
| Average time per page | 10 minutes or less | 3.8 minutes | 6.0 minutes | 3.4 minutes |
| Lowest memory left free | 1.5 GB or more | 5.2 GB | 5.8 GB | 6.1 GB |
| Real quotes per hour | | about 63 | about 42 | about 60 |

- **Why the 4B:** both Qwen models pass, and the 4B collects about 50% more real quotes per hour. It meets the
  quote target with nothing to spare. The 9B is the backup.
- **Accuracy:** one read-through found about 1 in 7 claims going beyond their quote, for both Qwen models
  (about 17 of 120 and 18 of 127). Claude's review is therefore required, not optional.
- **LFM** failed 9 of 10 pages until its thinking was limited to 1,000 tokens. The table shows the limited run.
- **Claude's facts** counts only facts still in the shortened page. Shortening lost 25 of Claude's 77 quotes,
  so step 4 must improve how pages are shortened.

## Is it useful?

- Claude works in short bursts. On 25 December it stopped soon after midnight, with its next regular
  rounds due in the afternoon. The server does nothing in those hours.
- The 4B reads about 15 pages an hour, so it reaches its limit of 100 pages in about 7 idle hours. One
  Claude research or check pass opens about 9.
- Claude gets short, checked notes, so it can spend more of its limited calls on judging.
- No model fees, and pages are read on our own server.

It will **not** make judgments better. It adds more raw evidence. If the trial in step 5 shows little
benefit, we stop there.

## When it runs

| Situation | Claude | Open model |
|---|---|---|
| Claude has work and calls left | Working | Off |
| Our daily call limit is reached | Waiting for midnight | **Reading** |
| Claude's own usage limit is reached | Retries every 30 minutes | **Reading** |
| Claude needs a new sign-in | Waiting for you | **Reading** |
| All rounds done, next one not due for 10 minutes or more | Idle | **Reading** |
| Claude becomes available again | Starts at once | Finishes its page, then unloads |
| You stop the run, or it ends | Off | Off |

It also stops at 100 pages a day, when free memory drops below 1.5 GB, or when it has nothing left to read.

## How it works

```mermaid
flowchart TD
    C[Claude agents] -->|leave searches and unread links| Q[(Reading list)]
    O[Orchestrator] -->|Claude idle or at a limit| L[Start open model]
    Q --> S[Code searches and opens a page]
    L --> S
    S --> T[Code keeps the relevant parts]
    T --> M[Qwen pulls out claims and exact quotes]
    M --> V{Quote really on the page?}
    V -->|no| X[Deleted]
    V -->|yes| N[(Collected, not reviewed)]
    N -->|Claude is back| R[Claude keeps or drops each note]
    R -->|kept| E[(Evidence for gaps)]
    N --> P[PDF report]
    E --> P
```

1. **Reading list.** Each Claude research round also returns up to five searches and any good links it
   did not open. Until some exist, the domain's queued questions are used as searches.
2. **Finding pages.** SearXNG, a free search tool on our server, runs the searches. Search engines may
   block it sometimes. Saved links still work then, and a paid search service is the backup.
3. **Reading.** Our code opens the page with the same safe reader used today and keeps the parts that
   match the question, up to 12,000 characters.
4. **Collecting.** Qwen returns up to five claims, each with an exact quote, in a fixed format.
5. **Checking.** Code deletes every quote that is not on the page, as it does for Claude.
6. **Reviewing.** The next Claude round in that domain receives up to 20 notes and keeps or drops each.
   This uses no extra Claude call. Only kept notes can support a gap or go to Pinecone.

Qwen never scores, approves or rejects a gap.

## How we host it

Two new services beside the orchestrator, both reachable only from the server itself:

| Service | Job | Limit |
|---|---|---|
| `reader-model` | llama.cpp server with Qwen, one page at a time | 8 GB memory, lowest processor priority, off by default |
| `searxng` | Web search for our code | 1 GB memory |

- The orchestrator starts and stops `reader-model`.
- If memory runs out, the system closes the model first, never the orchestrator.
- The llama.cpp version and model file are fixed and their checksums recorded. Neither updates itself.
- Thinking mode is turned off. It would add minutes to every page.
- llama.cpp's extra memory cache is turned off (`--cache-ram 0`), because it grew with every page.

## The PDF report

Built by code from the database, so it works without Claude or Qwen.

- **Reviewed gaps:** score, proof, evidence against and source links.
- **New findings, not reviewed yet:** a separate section, clearly marked.
- Made on request with `python3 -m app report --pdf`, and automatically when Claude reaches a limit
  (once a day at most).
- ntfy says it is ready. It is downloaded over Tailscale and never attached to the message, because
  anyone who knows the topic name could open it.

## Safety

- Qwen has no tools. It receives page text and returns text, so a harmful page cannot make it do anything.
- The model and search services are closed to the internet.
- Search engines see our search words, so these never contain personal details.
- One setting, `[reader] on = false`, turns everything off and restores today's behaviour.

## Steps

Each step ends with a decision. Nothing goes live without your yes.

**1. Test the model by hand: done, passed on 25 December.** Each model read pages that Claude had already
read. These were the targets:

| Check | Needed |
|---|---|
| Answers in the right format | 95% or more |
| Quotes really on the page | 80% or more |
| Finds the facts Claude used from those pages | 60% or more |
| Time per page | 10 minutes or less |
| Memory left free | 1.5 GB or more |

**2. PDF report.** Useful even without the reader.

**3. Search.** Install SearXNG and run 50 searches. Continue if at least 80% return results.

**4. Reader.** Add the reading list, the start and stop rules, the "not reviewed" status and Claude's
review. Shorten pages without losing key facts, and tell the model not to add conclusions the quote does
not state. Test it with invented data first.

**5. One-day trial.** Then compare: how many notes did Claude keep, and did any help a gap? Keep the
reader if Claude keeps at least one note in three.

### Code changes

| File | Change |
|---|---|
| `app/reader.py` (new) | Reading list, model calls, saving notes |
| `app/pdf.py` (new) | PDF report |
| `app/orchestrator.py` | Start and stop rules, notes passed to Claude, kept notes become evidence |
| `app/agents.py` | Research agent also returns searches, unread links and kept notes |
| `app/store.py` | Tables for the reading list and notes |
| `app/__main__.py` | `report --pdf`, reader shown on the live screen |
| `config.toml` | `[reader]` settings |
| `deploy/` | The two services |

## Risks

| Risk | What we do |
|---|---|
| Too slow | Trim pages further |
| Quotes from the 4B turn out too weak | Switch to the 9B, about 60% more time per page |
| Unimportant or misleading quotes | Claude reviews every note before it counts |
| Server runs out of memory | Memory limits, and the model is closed first |
| Searches blocked | Saved links, then a paid search service |
| Little benefit | The trial in step 5 decides |

## Cost

No model fees. The server's size does not change. A paid search service would be the only possible new cost.
