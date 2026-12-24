# Agent orchestrator

Finds market gaps with quoted proof, one research agent per domain, running for days on a Claude subscription through Claude Code. No Claude API key is used. The design is in [PLAN.md](PLAN.md).

## Commands

Run these from this folder:

| Command | What it does |
|---|---|
| `python3 -m app start` | Begin a run (3 days; change with `--days 7`) |
| `python3 -m app serve` | Run the orchestrator. Research only happens while this is on |
| `python3 -m app watch` | Live screen: which agent is doing what |
| `python3 -m app status` | Show progress |
| `python3 -m app round` | Run one extra round in every domain now, with about 5 extra calls per domain allowed today |
| `python3 -m app stop` | Stop all agents within a few seconds |
| `python3 -m app resume` | Continue after a stop |
| `python3 -m app resume defense` | Unpause one domain |
| `python3 -m app extend 4` | Add 4 days, also after the run has finished |
| `python3 -m app report` | Write `data/reports/final.md` now |
| `python3 -m app topic` | Create and show the private ntfy topic |
| `python3 -m app pinecone` | Connect Pinecone and send saved records |

Python 3.12 or newer is needed, and no other packages.

## Pinecone keys

On a Mac, each command asks for the key without showing it and saves it in the keychain:

```bash
security add-generic-password -U -s agent-orchestrator-pinecone -a write -w
```

```bash
security add-generic-password -U -s agent-orchestrator-pinecone -a read -w
```

The read key is optional; without it the write key is used for searching too. On a server, put the keys in `data/pinecone_write_key` and `data/pinecone_read_key`, readable only by you.

Without Pinecone everything still works, but search matches words instead of meaning.

## Changing things

Edit [config.toml](config.toml), then restart `serve`. To add a domain, copy a `[domains.x]` block. This also works during a run: the new domain starts with its own questions after the restart.

## Rehearse for free

Set `runner = "standin"` in a copy of the config, and point `ORCH_CONFIG` and `ORCH_HOME` at the copy and an empty folder. All results are then invented.

## Tests

```bash
uv run pytest -q -n 6
```

## Your data

`data/` holds the database, reports, ntfy topic and any key files. It is never saved to git. Copy that folder to back everything up.
