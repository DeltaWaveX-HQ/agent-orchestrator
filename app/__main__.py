"""Commands: python -m app <command>"""
import argparse, secrets, shutil, time
from urllib.parse import urlsplit
from . import chroma, orchestrator, reader, store
from .store import CFG, DOMAINS

def status():
    state, n = store.get("state", "not started"), time.time()
    when = lambda t: time.strftime("%d %b %H:%M", time.localtime(t))
    alive = n - (store.get("heartbeat") or 0) < 30
    print(f"Run: {state}" + (f", ends {when(store.get('ends'))}" if store.get("ends") else ""))
    print("Orchestrator:", "on" if alive else "off (start it with: serve)")
    if (store.get("paused_until") or 0) > n: print("Waiting until", when(store.get("paused_until")))
    print(f"Agent calls today: {store.calls_today()} of {store.call_limit()}")
    for d, x in DOMAINS.items():
        c = lambda t, s: store.value(f"select count(*) from {t} where domain=? and status=?", d, s)
        print(f"{x['name']:15} {c('rounds', 'done')} done, {c('rounds', 'running')} active, {c('rounds', 'failed')} failed | "
              f"{c('gaps', 'supported')} supported gaps | {c('questions', 'queued')} questions waiting" + (" | PAUSED" if store.get(f"paused:{d}") else ""))
    if CFG["reader"]["on"]: print("Reader:", reader.summary())
    for e in store.rows("select * from events order by ts desc limit 5"): print(when(e["ts"]), e["text"][:140])

DOING = {"research": ("Researcher", "is looking for the answer to"), "checker": ("Checker", "is trying to disprove this gap"),
         "database": ("Database agent", "is summarising what was found for"), "answer": ("Database agent", "is answering another agent"),
         "main": ("Main agent", "is reviewing progress and choosing the next questions"), "report": ("Main agent", "is writing the report")}

def screen(width):
    """One glance: who is working, on what, what just finished and what is next."""
    n, L = time.time(), []
    def line(text="", style=""):
        text = "".join(ch for ch in text if ch.isprintable())   # stored text came from the web
        text = text if len(text) < width else text[:width - 2] + "…"
        L.append(f"\033[{style}m{text}\033[0m" if style else text)
    name = lambda d: DOMAINS.get(d, {}).get("name", "")
    on, wait = n - (store.get("heartbeat") or 0) < 30, store.get("paused_until") or 0
    state = store.get("state", "not started") if on else "orchestrator is off"
    line(f"AGENTS: {state}   ends {time.strftime('%d %b %H:%M', time.localtime(store.get('ends') or n))}   "
         f"calls today {store.calls_today()}/{store.call_limit()}", "1")
    line(); line("WORKING NOW", "1;32")
    active = store.rows("select * from calls where seconds=0 and ts>=? order by ts", store.get("serving_since") or n) if on else []
    for c in active:
        who, what = DOING[c["role"]]
        line(f"● {name(c['domain'])} {who} {what}  ({int(n - c['ts']) // 60}m {int(n - c['ts']) % 60:02}s)".replace("●  ", "● "), "36")
        if c["about"]: line(f"    {c['about']}")
        if c["role"] in ("research", "checker"):
            pages = store.rows("select url from pages where round_id=? order by fetched desc", c["round_id"])
            line(f"    read {len(pages)} pages, last: {urlsplit(pages[0]['url']).hostname}" if pages else "    searching the web", "2")
    if not active:
        line(f"  Waiting until {time.strftime('%H:%M', time.localtime(wait))} (usage or daily limit)" if wait > n else "  Nobody right now. The next round starts by itself.")
    if CFG["reader"]["on"]:
        line(); line("READER (open model, works day and night)", "1;35")
        r = store.get("reader") or {}
        if n - r.get("since", 0) > 1500: line("  Not running")
        elif r["what"] == "waiting": line(f"  Waiting: {r['about']}")
        else:
            line(f"● {name(r['domain'])}: {r['what']}  ({int(n - r['since']) // 60}m {int(n - r['since']) % 60:02}s)", "36"); line(f"    {r['about']}")
        line(f"  {reader.summary()}", "2")
        for x in store.rows("select domain, claim from notes order by id desc limit 2"): line(f"    {name(x['domain'])}: {x['claim']}", "2")
    line(); line("JUST FINISHED", "1;33")
    for r in store.rows("select r.*, q.text from rounds r join questions q on q.id=r.question_id where r.status!='running' order by finished desc limit 4"):
        found = store.value("select count(*) from records where kind='finding' and round_id=?", r["id"])
        gaps = store.value("select count(*) from gaps where round_id=?", r["id"])
        line(f"{'✓' if r['status'] == 'done' else '✗'} {name(r['domain'])}: {found} findings, {gaps} new gaps" if r["status"] == "done" else f"✗ {name(r['domain'])}: failed")
        line(f"    {r['text']}", "2")
    line(); line("NEXT", "1;34")
    last = {r["domain"]: r for r in store.rows("select domain, max(started) t, sum(status='running') busy from rounds group by domain")}
    soon = sorted((max(orchestrator.next_round(last[d]["t"]), n) if d in last else 0, i, d) for i, d in enumerate(DOMAINS)
                  if not store.get(f"paused:{d}") and not (d in last and last[d]["busy"]))
    for t, _, d in soon[:4]:
        q = store.one(orchestrator.QUEUE, d, 1)
        if q: line(f"  {name(d)} ({'when an agent is free' if t <= n else 'about ' + time.strftime('%d %b %H:%M', time.localtime(t))}): {q['text']}")
    g = {r["status"]: r["n"] for r in store.rows("select status, count(*) n from gaps group by status")}
    line(); line(f"GAPS SO FAR: {g.get('supported', 0)} supported, {g.get('weak', 0)} weak, {g.get('rejected', 0)} rejected, "
                 f"{g.get('candidate', 0) + g.get('thin', 0)} still being checked", "1")
    return "\n".join(L)

def watch():
    try:
        while True:
            print("\033[2J\033[H" + screen(shutil.get_terminal_size().columns) + "\n\nCtrl+C closes this screen. The agents keep running.", flush=True)
            time.sleep(3)
    except KeyboardInterrupt: print()

def main():
    p = argparse.ArgumentParser(prog="python -m app")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("serve", help="run the orchestrator")
    s.add_parser("start", help="begin a run").add_argument("--days", type=float, default=CFG["run"]["days"])
    s.add_parser("extend", help="add days").add_argument("days", type=float)
    s.add_parser("resume", help="continue after stop, or unpause a domain").add_argument("domain", nargs="?", choices=list(DOMAINS))
    for n, h in dict(stop="stop all agents now", round="run one extra round in every domain now", status="show progress", watch="live screen: who is doing what", update="review and install the newest version from GitHub", report="write a report now", topic="show the ntfy topic", read="run the 24/7 reader", notes="show the newest collected notes", chroma="add saved records to ChromaDB").items(): s.add_parser(n, help=h)
    s.add_parser("reader", help="switch the reader on or off").add_argument("switch", choices=["on", "off"])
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
    elif a.cmd == "read": reader.serve()
    elif a.cmd == "reader": store.put("reader_off", a.switch == "off"); print(f"The reader is {a.switch}." + (" It finishes its current page first." if a.switch == "off" else ""))
    elif a.cmd == "notes":
        for x in store.rows("select * from notes order by id desc limit 20"):
            print("".join(ch for ch in f"[{x['status']}] {DOMAINS.get(x['domain'], {}).get('name', '')}: {x['claim']} | \"{x['quote']}\" | {x['url']}" if ch.isprintable()) + "\n")
    elif a.cmd == "chroma":
        try: print("Records added:", chroma.sync(), "| in ChromaDB now:", len(chroma.call("ids", name=chroma.RECORDS)["ids"]))
        except chroma.ChromaError as e: raise SystemExit(str(e))
    elif a.cmd == "watch": watch()
    elif a.cmd == "update":
        from . import update
        try: update.main()
        except update.Stop as e: raise SystemExit(str(e))
        except (KeyboardInterrupt, EOFError): raise SystemExit("\nCancelled. Nothing changed.")
    elif a.cmd == "round": orchestrator.round_now(); print("Every domain will run one round now. See it with: watch")
    elif a.cmd == "topic":
        f = store.HOME / "ntfy_topic"
        if not f.exists():
            f.write_text("gaps-" + secrets.token_urlsafe(18)); f.chmod(0o600)
        print("Subscribe to this topic in the ntfy app, and keep it private:", f.read_text())
    else: status()

if __name__ == "__main__":
    main()
