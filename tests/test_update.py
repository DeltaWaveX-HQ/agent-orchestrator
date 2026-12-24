"""Runs the real update command in a copy of the project, with a pretend systemctl and a local git repository."""
import json, os, pty, re, shutil, subprocess, sys, time
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = '''#!%s
import os, signal, subprocess, sys, time
root, pid, cmd = %r, %r, sys.argv[2]
def alive():
    try: p = int(open(pid).read()); os.kill(p, 0); return True
    except (OSError, ValueError): return False
if cmd == "stop" and alive():
    p = int(open(pid).read()); os.kill(p, signal.SIGKILL)
    for _ in range(50):
        if not alive(): break
        time.sleep(0.05)
if cmd == "start":
    if os.fork() == 0:
        os.setsid()
        if os.fork(): os._exit(0)
        for f in (0, 1, 2): os.close(f)
        for f in (0, 1, 2): os.open(os.devnull, os.O_RDWR)
        p = subprocess.Popen([sys.executable, "-m", "app", "serve"], cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        open(pid, "w").write(str(p.pid)); p.wait(); os._exit(0)
    os.wait(); time.sleep(0.3)
if cmd == "is-active": print("active" if alive() else "failed")
'''

class Server:
    def __init__(self, tmp):
        self.live, self.repo, self.home = tmp / "live", tmp / "repo", tmp / "live" / "data"
        for d in (self.live, self.repo):
            for name in ("app", "deploy"): shutil.copytree(ROOT / name, d / name, ignore=shutil.ignore_patterns("__pycache__"))
            (d / "tests").mkdir(); (d / "tests/test_ok.py").write_text("def test_ok(): pass\n")
            shutil.copy(ROOT / "uv.lock", d / "uv.lock")
            t = (ROOT / "config.toml").read_text().replace("[run]", "[run]\ntick_seconds = 0.1")
            head, *domains = re.split(r"(?m)^(?=\[domains\.)", t)
            t = re.sub(r'(?m)^runner = \S+', 'runner = "standin"', head + "".join(domains[:2]))
            t = re.sub(r'(?m)^repo = \S+', f'repo = "{self.repo}"', re.sub(r'(?m)^healthy_seconds = \S+', 'healthy_seconds = 1', t))
            (d / "config.toml").write_text(t)
        self.home.mkdir(); (self.home / "pinecone_write_key").write_text("private")
        self.git("init", "-q", "-b", "main"); self.push("first")
        (tmp / "bin").mkdir(); f = tmp / "bin/systemctl"
        f.write_text(FAKE % (sys.executable, str(self.live), str(tmp / "pid"))); f.chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("ORCH_", "PYTEST_"))} | {"PATH": f"{tmp / 'bin'}:{os.environ['PATH']}"}
        self.systemctl = lambda c: subprocess.run([f, "--user", c, "x"], env=self.env, capture_output=True, text=True).stdout.strip()
    def git(self, *a): subprocess.run(["git", "-c", "user.name=Friend", "-c", "user.email=f@example.com", *a], cwd=self.repo, check=True, capture_output=True)
    def push(self, text): self.git("add", "-A"); self.git("commit", "-qm", text)
    def edit(self, name, old, new):
        p = self.repo / name; t = p.read_text(); assert old in t; p.write_text(t.replace(old, new, 1))
    def cli(self, *a): return subprocess.run([sys.executable, "-m", "app", *a], cwd=self.live, env=self.env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    def update(self, *answers):
        ours, theirs = pty.openpty()
        p = subprocess.Popen([sys.executable, "-m", "app", "update"], cwd=self.live, env=self.env, stdin=theirs, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        os.write(ours, "".join(a + "\n" for a in answers).encode())
        try: return p.communicate(timeout=90)[0]
        finally: os.close(ours); os.close(theirs)
    def value(self, sql): return subprocess.run([sys.executable, "-c", f"from app import store; print(store.value({sql!r}))"], cwd=self.live, env=self.env, capture_output=True, text=True).stdout.strip()

@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path); s.cli("start"); s.systemctl("start")
    end = time.time() + 30
    idle = "select (select count(*) from rounds where status='done')=2 and not exists(select 1 from gaps where status='candidate')"
    while s.value(idle) != "1" and time.time() < end: time.sleep(0.3)
    yield s
    s.systemctl("stop")

def test_update_installs_only_after_yes_and_keeps_the_run(server):
    s = server
    assert "Already up to date" in s.update()
    s.edit("app/orchestrator.py", '"""Decides', '"""NEW VERSION \x1b[2K decides')
    (s.repo / "deploy/orchestrator.service").unlink()
    (s.repo / "config.toml").open("a").write('\n[domains.extra]\nname = "Extra"\nscope = "Extra"\nquestions = ["What is missing in the extra domain?"]\n')
    s.push("Add a domain")
    out = s.update("", "no")
    assert "Friend" in out and "+name = \"Extra\"" in out and "\\u001b[2K" in out and "\x1b" not in out   # hidden codes are made visible
    assert "Cancelled" in out and "NEW VERSION" not in (s.live / "app/orchestrator.py").read_text()
    assert "needs your yes" in s.cli("update").stderr                                              # scripts cannot approve
    out = s.update("", "yes")
    assert "is live" in out and "1 passed" in out, out
    assert "NEW VERSION" in (s.live / "app/orchestrator.py").read_text() and not (s.live / "deploy/orchestrator.service").exists()
    assert (s.home / "pinecone_write_key").read_text() == "private" and s.systemctl("is-active") == "active"
    end = time.time() + 20
    while s.value("select count(*) from rounds where domain='extra' and status='done'") != "1" and time.time() < end: time.sleep(0.3)
    assert s.value("select count(*) from rounds") == "3"                                           # old rounds kept, new domain joined
    assert "Already up to date" in s.update()

def test_failed_tests_install_nothing(server):
    s = server
    (s.repo / "tests/test_ok.py").write_text("def test_ok(): assert False\n"); s.edit("app/store.py", '"""Settings', '"""BROKEN'); s.push("bad")
    assert "tests failed" in s.update("", "yes") and "BROKEN" not in (s.live / "app/store.py").read_text()
    assert s.systemctl("is-active") == "active" and s.value("select v from settings where k='paused_until'") in ("None", "0")

def test_version_that_does_not_start_is_undone(server):
    s = server
    s.edit("app/orchestrator.py", "    o = Orchestrator()\n", "    store.run('delete from records'); raise SystemExit('cannot start')\n")
    (s.repo / "app/extra.py").write_text("x = 1\n"); s.push("breaks at start")
    before = s.value("select count(*) from records")
    out = s.update("", "yes")
    assert "old version is back and running" in out, out
    assert "cannot start" not in (s.live / "app/orchestrator.py").read_text() and not (s.live / "app/extra.py").exists()
    assert s.value("select count(*) from records") == before != "0" and s.systemctl("is-active") == "active"
    assert s.value("select v from settings where k='paused_until'") in ("None", "0")

def test_update_cannot_touch_private_data(server):
    s = server
    (s.repo / "data").mkdir(); (s.repo / "data/pinecone_write_key").write_text("stolen"); s.git("add", "-f", "data"); s.push("sneaky")
    assert "Refused" in s.update("", "yes") and (s.home / "pinecone_write_key").read_text() == "private"
    s.git("rm", "-rqf", "data"); (s.repo / "app/link.py").symlink_to("/etc/passwd"); s.push("link")
    assert "Refused" in s.update("", "yes")
