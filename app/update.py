"""Updates the server from GitHub: show the change, wait for a yes, test it, install it, undo it if it does not start."""
import difflib, fcntl, hashlib, importlib.util, io, json, os, shutil, signal, sqlite3, subprocess, sys, tarfile, tempfile
import time, tomllib, urllib.request, zipfile
from pathlib import Path
from . import store

ROOT, CFG = store.ROOT, store.CFG["update"]
SERVICE = "orchestrator"
HELPERS = ("chroma", "reader", "dashboard", "website")   # they run code from the same folder
KEEP = {"data", ".venv", ".git", "__pycache__", ".pytest_cache", "graphify-out"}   # an update may never contain these
TEST_TOOLS = ("pytest", "pytest-xdist", "execnet", "iniconfig", "packaging", "pluggy", "pygments")

class Stop(Exception): """The update cannot go on. Nothing is left half done."""

def say(text=""):
    try: print(text, flush=True)
    except OSError: pass   # the terminal was closed; finishing safely matters more

def visible(text):
    """Pushed text could hide lines with control characters, so those are shown as codes."""
    return "".join(c if c.isprintable() or c in "\n\t" else f"\\u{ord(c):04x}" for c in text)

def git(*a):
    r = subprocess.run(["git", "--git-dir", str(store.HOME / "update.git"), *a], capture_output=True)
    if r.returncode: raise Stop("GitHub could not be read: " + visible(r.stderr.decode("utf-8", "replace"))[-300:])
    return r.stdout

def newest():
    if not (store.HOME / "update.git").exists(): git("init", "-q", "--bare")
    git("fetch", "-q", "--no-tags", CFG["repo"], f"+refs/heads/{CFG['branch']}:refs/heads/new")
    return git("rev-parse", "refs/heads/new").decode().strip()

def files_in(commit):
    """The files of one exact commit. What is shown, tested and installed all comes from here."""
    out = {}
    with tarfile.open(fileobj=io.BytesIO(git("archive", "--format=tar", commit))) as t:
        for m in t:
            if m.isdir(): continue
            parts = Path(m.name).parts
            if not m.isfile() or ".." in parts or m.name.startswith("/") or KEEP & set(parts):
                raise Stop(f"Refused: the update contains {visible(m.name)}, which is not allowed.")
            out[m.name] = t.extractfile(m).read()
    if "app/__main__.py" not in out or "config.toml" not in out: raise Stop("Refused: this does not look like the orchestrator.")
    return out

def sha(b): return hashlib.sha256(b).hexdigest()

def on_disk(name):
    p = ROOT / name
    return p.read_bytes() if p.is_file() else None

def write(folder, files):
    for name, data in files.items():
        p = folder / name
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".new")
        tmp.write_bytes(data); os.replace(tmp, p)

def compare(new, record):
    """Changes from what is really on this machine to the new version."""
    known = record.get("files", {})
    gone = [n for n in known if n not in new and on_disk(n) is not None]
    changed = {n: (on_disk(n), new.get(n)) for n in [*sorted(new), *gone] if on_disk(n) != new.get(n)}
    local = [n for n, (old, _) in changed.items() if n in known and old is not None and sha(old) != known[n]]
    return changed, local

def describe(changed):
    out = []
    for name, (old, new) in changed.items():
        a, b = [(x or b"").decode("utf-8", "backslashreplace").split("\n") for x in (old, new)]
        out.append(f"=== {name}" + (" (new file)" if old is None else " (deleted)" if new is None else ""))
        out += [*difflib.unified_diff(a, b, "now", "after the update", lineterm=""), ""]
    return visible("\n".join(out))

def review(commit, changed, local, record):
    say(f"New version {commit[:7]} from {CFG['repo']}\n")
    form = "--format=  %h %an, %ar: %s"
    try: log = git("log", "-30", form, f"{record['commit']}..{commit}")
    except (Stop, KeyError): log = git("log", "-5", form, commit)
    say(visible(log.decode("utf-8", "replace")))
    for name, (old, new) in changed.items(): say(f"  {'added  ' if old is None else 'deleted' if new is None else 'changed'}  {visible(name)}")
    if local: say("\nEdited on this machine, and the edits will be replaced: " + ", ".join(map(visible, local)))
    if any(n.startswith("deploy/") for n in changed): say("\nA file in deploy/ changed. It is not applied automatically; copy it by hand if you want it.")
    input("\nPress Enter to read every changed line (q closes the reader): ")
    text = describe(changed)
    if sys.stdout.isatty() and shutil.which("less"): subprocess.run(["less"], input=text.encode(), env=os.environ | {"LESSSECURE": "1"})
    else: say(text)
    say("This code will run with access to your Claude login.")
    if input("Type yes to test and install it: ").strip().lower() != "yes": raise Stop("Cancelled. Nothing changed.")

def test_tools():
    """The folder that holds pytest, downloaded if needed. Versions and checksums come from the current uv.lock."""
    found = importlib.util.find_spec("pytest")
    if found and importlib.util.find_spec("xdist"): return str(Path(found.origin).parent.parent)
    lock = (ROOT / "uv.lock").read_bytes()
    folder = store.HOME / "testtools" / sha(lock)[:12]
    if folder.exists(): return str(folder)
    say("Getting the test tools...")
    packages = {p["name"]: p for p in tomllib.loads(lock.decode())["package"]}
    part = folder.with_name(folder.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    for name in TEST_TOOLS:
        wheel = next(w for w in packages[name]["wheels"] if w["url"].endswith("-none-any.whl"))
        try:
            with urllib.request.urlopen(wheel["url"], timeout=60) as r: data = r.read()
        except OSError: raise Stop("The test tools could not be downloaded. Nothing changed.")
        if "sha256:" + sha(data) != wheel["hash"]: raise Stop(f"The download of {name} did not match its checksum.")
        zipfile.ZipFile(io.BytesIO(data)).extractall(part)
    part.rename(folder)
    return str(folder)

def try_out(files):
    """Run the new version's tests, then open a copy of the live data with it, all away from the live folder."""
    tools = test_tools()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "CLAUDE", "ANTHROPIC_", "PYTEST_"))} | {"PYTHONDONTWRITEBYTECODE": "1"}
    with tempfile.TemporaryDirectory() as t:
        new, data = Path(t) / "new", Path(t) / "data"
        data.mkdir(); write(new, files)
        say("Running the tests (one to two minutes)...")
        try: r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-n", "3", "-p", "no:cacheprovider"], cwd=new, stdin=subprocess.DEVNULL,
                                env=env | {"PYTHONPATH": tools}, capture_output=True, text=True, timeout=900)
        except subprocess.TimeoutExpired: raise Stop("The tests took too long. Nothing changed.")
        if r.returncode: raise Stop(visible((r.stdout + r.stderr)[-2500:]) + "\nThe tests failed, so nothing was installed.")
        say("  " + visible(r.stdout.strip().split("\n")[-1]))
        copy_db(store.HOME / "orchestrator.db", data / "orchestrator.db")
        r = subprocess.run([sys.executable, "-m", "app", "status"], cwd=new, env=env | {"ORCH_HOME": str(data)}, capture_output=True, text=True, timeout=60)
        if r.returncode: raise Stop(visible(r.stderr[-1500:]) + "\nThe new version cannot open your data, so nothing was installed.")

def copy_db(a, b):
    src, dst = sqlite3.connect(a, timeout=30), sqlite3.connect(b)
    try: src.backup(dst)
    finally: src.close(); dst.close()
    os.chmod(b, 0o600)

def service(*a, must=True, names=(SERVICE,)):
    env = {"XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}"} | os.environ
    r = subprocess.run(["systemctl", "--user", *a, *names], env=env, capture_output=True, text=True)
    if must and r.returncode: raise Stop("The service did not respond: " + r.stderr[-300:])
    return r.stdout.strip()

def wait_for_agents():
    """Let working agents finish, so no Claude use is wasted."""
    for n in range(750):
        if not store.value("select count(*) from calls where seconds=0 and ts>=?", store.get("serving_since") or 0): return
        if n == 0: say("Waiting for the agents that are working now to finish. Ctrl+C cancels.")
        time.sleep(2)
    raise Stop("The agents did not finish in time. Nothing changed; try again later.")

def healthy(seconds):
    """The version just started must stay up and keep its clock ticking."""
    begun = time.time()
    while time.time() - begun < seconds + 30:
        time.sleep(1)
        up = store.get("serving_since") or 0
        if up >= begun - 5 and store.get("heartbeat", 0) - up >= seconds and service("is-active", must=False) == "active":
            return subprocess.run([sys.executable, "-m", "app", "status"], cwd=ROOT, capture_output=True, timeout=60).returncode == 0
    return False

def put_in_place(files, remove):
    write(ROOT, files)
    for n in remove: (ROOT / n).unlink(missing_ok=True)

def install(commit, files, changed):
    saved = store.HOME / "before-update"
    shutil.rmtree(saved, ignore_errors=True); saved.mkdir(mode=0o700)
    old = {n: a for n, (a, b) in changed.items() if a is not None}
    write(saved / "files", old)
    before = {s: signal.signal(s, signal.SIG_IGN) for s in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)}   # never stop half way
    try:
        try:
            service("stop")
            copy_db(store.HOME / "orchestrator.db", saved / "orchestrator.db")
            put_in_place({n: b for n, (a, b) in changed.items() if b is not None}, [n for n, (a, b) in changed.items() if b is None])
            service("start")
            say("Installed. Checking that it runs...")
            if not healthy(CFG["healthy_seconds"]): raise Stop("The new version did not start properly.")
        except Exception as e:
            say(f"{e}\nGoing back to the old version...")
            service("stop", must=False)
            put_in_place(old, [n for n, (a, b) in changed.items() if a is None])
            if (saved / "orchestrator.db").exists():
                for x in ("-wal", "-shm"): (store.HOME / f"orchestrator.db{x}").unlink(missing_ok=True)
                shutil.copy2(saved / "orchestrator.db", store.HOME / "orchestrator.db")
            service("start", must=False)
            raise Stop("The old version is back and running." if healthy(3) else
                       f"PROBLEM: the old version was put back but is not running. A copy is in {saved}.")
        remember(commit, files)
    finally:
        service("try-restart", must=False, names=HELPERS)   # whichever version is now in place
        for s, h in before.items(): signal.signal(s, h)

def remember(commit, files):
    (store.HOME / "installed.json").write_text(json.dumps({"commit": commit, "files": {n: sha(b) for n, b in files.items()}}))

def main():
    if not sys.stdin.isatty(): raise Stop("Run this yourself in a terminal: an update needs your yes.")
    if not shutil.which("systemctl"): raise Stop("Updates run on the server, where the orchestrator is a service.")
    service("cat")
    lock = open(store.HOME / "update.lock", "w")
    try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError: raise Stop("Another update is already running.")
    f = store.HOME / "installed.json"
    record = json.loads(f.read_text()) if f.exists() else {}
    commit = newest()
    files = files_in(commit)
    changed, local = compare(files, record)
    if not changed:
        remember(commit, files); say(f"Already up to date ({commit[:7]})."); return
    review(commit, changed, local, record)
    try_out(files)
    if any(on_disk(n) != a for n, (a, b) in changed.items()): raise Stop("Files here changed during the update. Nothing was installed; run it again.")
    was, mine = store.get("paused_until") or 0, time.time() + 3600
    store.put("paused_until", mine)   # no new agents start until the update is over
    try:
        wait_for_agents()
        install(commit, files, changed)
        say(f"Done. Version {commit[:7]} is live, and the run carries on.")
    finally:
        if store.get("paused_until") == mine: store.put("paused_until", was)
