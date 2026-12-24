"""Commands: python -m app <command>"""
import argparse, secrets, time
from . import orchestrator, pinecone, store
from .store import CFG, DOMAINS

def status():
    state, n = store.get("state", "not started"), time.time()
    when = lambda t: time.strftime("%d %b %H:%M", time.localtime(t))
    alive = n - (store.get("heartbeat") or 0) < 30
    print(f"Run: {state}" + (f", ends {when(store.get('ends'))}" if store.get("ends") else ""))
    print("Orchestrator:", "on" if alive else "off (start it with: serve)")
    if (store.get("paused_until") or 0) > n: print("Waiting until", when(store.get("paused_until")))
    print(f"Agent calls today: {store.calls_today()} of {CFG['limits']['calls_per_day']}")
    for d, x in DOMAINS.items():
        c = lambda t, s: store.value(f"select count(*) from {t} where domain=? and status=?", d, s)
        print(f"{x['name']:15} {c('rounds', 'done')} done, {c('rounds', 'running')} active, {c('rounds', 'failed')} failed | "
              f"{c('gaps', 'supported')} supported gaps | {c('questions', 'queued')} questions waiting" + (" | PAUSED" if store.get(f"paused:{d}") else ""))
    for e in store.rows("select * from events order by ts desc limit 5"): print(when(e["ts"]), e["text"][:140])

def main():
    p = argparse.ArgumentParser(prog="python -m app")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("serve", help="run the orchestrator")
    s.add_parser("start", help="begin a run").add_argument("--days", type=float, default=CFG["run"]["days"])
    s.add_parser("extend", help="add days").add_argument("days", type=float)
    s.add_parser("resume", help="continue after stop, or unpause a domain").add_argument("domain", nargs="?", choices=list(DOMAINS))
    for n, h in dict(stop="stop all agents now", status="show progress", report="write a report now", topic="show the ntfy topic", pinecone="connect Pinecone and send saved records").items(): s.add_parser(n, help=h)
    a = p.parse_args()
    store.init()
    if a.cmd == "serve": orchestrator.serve()
    elif a.cmd == "start": orchestrator.start(a.days); status()
    elif a.cmd == "stop":
        if store.get("state") != "running": raise SystemExit("Nothing is running.")
        store.put("state", "stopped"); print("Stopped. Unfinished rounds continue after: resume")
    elif a.cmd == "resume":
        if a.domain:
            store.put(f"paused:{a.domain}", False); store.put(f"fails:{a.domain}", 0)
        elif store.get("state") == "stopped": store.put("state", "running")
        else: raise SystemExit("The run is not stopped.")
        store.put("paused_until", 0); status()
    elif a.cmd == "extend":
        if not store.get("ends"): raise SystemExit("Nothing to extend. Use start.")
        store.put("ends", max(store.get("ends"), time.time()) + a.days * 86400)
        if store.get("state") == "finished": store.put("state", "running")
        status()
    elif a.cmd == "report": orchestrator.write_report(); print(store.HOME / "reports" / "final.md")
    elif a.cmd == "pinecone":
        try: print("Connected:", pinecone.setup()); print("Records sent:", pinecone.sync())
        except pinecone.PineconeError as e: raise SystemExit(str(e))
    elif a.cmd == "topic":
        f = store.HOME / "ntfy_topic"
        if not f.exists():
            f.write_text("gaps-" + secrets.token_urlsafe(18)); f.chmod(0o600)
        print("Subscribe to this topic in the ntfy app, and keep it private:", f.read_text())
    else: status()

if __name__ == "__main__":
    main()
