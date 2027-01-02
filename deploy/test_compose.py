# SPDX-License-Identifier: AGPL-3.0-only
"""The observation pilot in compose.yml, started for real with synthetic mail.

Run: python -m pytest -q deploy

Needs Docker and internet access. Unlike the tests in integration/, Rspamd
downloads its rule lists and asks real DNS servers here. The services run as a
separate project with their own volumes, which are removed afterwards.
"""

import json
import os
import random
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ("rspamd", "redis", "unbound")


class Pilot:
    def __init__(self, tmp):
        self.mail, self.accounts = tmp / "mail", tmp / "accounts.yml"
        self.mail.mkdir()
        self.configure("shadow")
        self.env = {**os.environ, "MAIL_DIR": str(self.mail), "ACCOUNTS_FILE": str(self.accounts)}

    def configure(self, mode):
        # Reserved name, so no connection is ever made.
        self.accounts.write_text(json.dumps({"accounts": [{
            "name": "a", "user": "u@example.org", "password": "synthetic", "imap_host": "imap.invalid", "mode": mode,
        }]}))

    def __call__(self, *args, data=None, timeout=300):
        return subprocess.run(
            ["docker", "compose", "-p", "rig-pilot-test", "--profile", "*", *args], cwd=ROOT, env=self.env,
            input=data, capture_output=True, text=True, timeout=timeout,
        )

    def ok(self, *args, **kwargs):
        done = self(*args, **kwargs)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def python(self, service, code, data=None):
        """Run Python code in a fresh container of one of our own services."""
        return self.ok("run", "--rm", "-T", "--no-deps", "--entrypoint", "python", service, "-c", code, data=data)

    def symbols(self, raw):
        return json.loads(self.python("evaluate", """
import json, sys
sys.path.insert(0, "/app")
import filter
print(json.dumps(filter.rspamd_check(sys.stdin.buffer.read(), "u@example.org")[1]))
""", data=raw))


@pytest.fixture(scope="session")
def pilot(tmp_path_factory):
    pilot = Pilot(tmp_path_factory.mktemp("pilot"))
    if subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not running")
    try:
        pilot.ok("build")
        pilot.ok("up", "-d", "--wait", *SERVICES)
        yield pilot
    finally:
        pilot("down", "-v", "--remove-orphans")


def mail(subject="Minutes", headers="", body="See you at the meeting on Thursday."):
    return (
        f"{headers}From: sender@example.com\r\nTo: u@example.org\r\nSubject: {subject}\r\n"
        f"Message-ID: <{abs(hash((subject, body)))}@example.com>\r\nDate: Mon, 28 Dec 2026 12:00:00 +0100\r\n"
        f"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n"
    )


# ----- configuration --------------------------------------------------------


def test_images_are_pinned_and_no_port_is_published(pilot):
    config = json.loads(pilot.ok("config", "--format", "json"))
    for name, service in config["services"].items():
        assert "ports" not in service and service.get("network_mode", "none") == "none", name
        assert "build" in service or re.search(r":[\d.]+[\w.-]*@sha256:[0-9a-f]{64}$", service["image"]), name
        assert service["read_only"] and service["cap_drop"] == ["ALL"], name
    for dockerfile in ("filter/Dockerfile", "deploy/unbound/Dockerfile"):
        bases = re.findall(r"^FROM (.+)$", (ROOT / dockerfile).read_text(), re.MULTILINE)
        assert bases and all(re.search(r":[\d.]+[\w.-]*@sha256:[0-9a-f]{64}$", base) for base in bases), dockerfile
    running = [json.loads(line) for line in pilot.ok("ps", "--format", "json").splitlines()]
    assert {s["Service"] for s in running} == set(SERVICES)
    assert not [p for s in running for p in s["Publishers"] or () if p["PublishedPort"]]


@pytest.mark.parametrize(("path", "kind"), [(None, "volume"), ("/srv/state", "bind")])
def test_database_can_live_in_a_folder(pilot, monkeypatch, path, kind):
    """Gateway and review must use the same place."""
    if path:
        monkeypatch.setitem(pilot.env, "STATE_PATH", path)
    services = json.loads(pilot.ok("config", "--format", "json"))["services"]
    for name in ("gateway", "review"):
        mount, = services[name]["volumes"]
        assert (mount["type"], mount["source"], mount["target"]) == (kind, path or "state", "/state")


# ----- isolation ------------------------------------------------------------

REACH = """
import json, socket
def reach(host, port):
    try:
        socket.create_connection((host, port), timeout=3).close()
        return True
    except OSError:
        return False
targets = [("rspamd", 11332), ("rspamd", 11333), ("rspamd", 11334), ("redis", 6379), ("unbound", 53), ("maps.rspamd.com", 443), ("157.180.118.77", 443)]
print(json.dumps([f"{h}:{p}" for h, p in targets if reach(h, p)]))
"""


def test_exported_mail_can_only_go_to_rspamd(pilot):
    assert json.loads(pilot.python("evaluate", REACH)) == ["rspamd:11333"]


def test_account_access_reaches_the_internet_but_not_redis(pilot):
    assert json.loads(pilot.python("account", REACH)) == ["rspamd:11333", "maps.rspamd.com:443", "157.180.118.77:443"]


def test_redis_has_no_way_out(pilot):
    assert pilot("exec", "-T", "redis", "nc", "-z", "-w", "3", "157.180.118.77", "443").returncode != 0
    assert pilot("exec", "-T", "unbound", "nc", "-z", "-w", "3", "157.180.118.77", "443").returncode == 0  # control


def test_exported_mail_is_read_only_and_credentials_are_absent(pilot):
    (pilot.mail / "probe.txt").write_text("unchanged")
    out = pilot.python("evaluate", """
import os
print(os.getuid(), os.path.exists("/run/secrets"))
for path in ("/mail/probe.txt", "/app/filter.py", "/mail/new"):
    try:
        open(path, "a").write("x")
        print("written")
    except OSError:
        print("refused")
""")
    assert out.split() == ["99", "False", "refused", "refused", "refused"]
    assert (pilot.mail / "probe.txt").read_text() == "unchanged"


# ----- operation ------------------------------------------------------------


def test_exported_mail_is_evaluated(pilot):
    for name, n in (("ham", 3), ("spam", 2)):
        (pilot.mail / name).mkdir()
        for i in range(n):
            (pilot.mail / name / f"{i}.eml").write_text(mail(f"Minutes {i}"), newline="")
    out = pilot.ok("run", "--rm", "-T", "evaluate", "ham", "spam")
    rows = {line.split()[0]: line.split()[1:5] for line in out.splitlines() if line.strip()}
    assert rows["ham"] == ["3", "3", "0", "0"] and rows["spam"] == ["2", "2", "0", "0"]
    assert "TEMPFAIL" not in out


def test_observation_starts_without_a_controller_password(pilot):
    pilot.configure("shadow")
    pilot.ok("up", "-d", "--wait", "gateway")
    try:
        out = pilot.ok("logs", "gateway")
        assert "observation only" in out and "connection error" in out  # imap.invalid
        running = pilot.ok("run", "--rm", "-T", "review", "a")
    finally:
        pilot.ok("rm", "-sf", "gateway")
    # The database opens read-only while the service runs and after it has stopped.
    for out in (running, pilot.ok("run", "--rm", "-T", "review", "a")):
        assert "Recorded so far: 0 messages" in out and "No result yet" in out
    assert pilot("run", "--rm", "-T", "review", "b").returncode == 2


def test_review_has_no_network_and_no_credentials(pilot):
    assert json.loads(pilot.python("review", REACH)) == []
    assert pilot.python("review", "import os; print(os.path.exists('/run/secrets'))").strip() == "False"


@pytest.mark.parametrize("command", [("gateway",), ("account", "account", "a", "INBOX")])
def test_active_mode_is_refused(pilot, command):
    pilot.configure("move")
    try:
        done = pilot("run", "--rm", "-T", *command)
    finally:
        pilot.configure("shadow")
    assert done.returncode != 0 and "only mode shadow is allowed" in done.stdout + done.stderr


UNKNOWN_KEY = (
    "DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed; d=example.com; s=none;\r\n"
    "\th=from:subject; bh=AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=; b=AAAA\r\n"
)


def test_dns_survives_a_new_resolver_container(pilot):
    """A key that does not exist is a final answer. Without DNS it is a temporary failure."""
    assert "R_DKIM_PERMFAIL" in pilot.symbols(mail("before", UNKNOWN_KEY))
    pilot.ok("rm", "-sf", "unbound")
    # Takes the first free address, as another container might after a reboot.
    other = subprocess.check_output([
        "docker", "run", "-d", "--rm", "--network", "rig-pilot-test_dns", "--entrypoint", "sleep",
        "rspamd-imap-gateway-unbound:local", "120",
    ], text=True).strip()
    try:
        assert "R_DKIM_TEMPFAIL" in pilot.symbols(mail("without", UNKNOWN_KEY))  # control
        pilot.ok("up", "-d", "--wait", "--no-deps", "unbound")
        assert "R_DKIM_PERMFAIL" in pilot.symbols(mail("after", UNKNOWN_KEY))
    finally:
        subprocess.run(["docker", "rm", "-f", other], capture_output=True)
        pilot.ok("up", "-d", "--wait", "--no-deps", "unbound")


# ----- learning trial -------------------------------------------------------

SPAM = "loan winner bonus payout casino discount click exclusive bitcoin yield guaranteed parcel verify locked urgent".split()
HAM = "minutes meeting thursday attached invoice family garden holiday school club appointment heating birthday photos bicycle".split()


def write_mail(pilot, folder, spam_words, ham_words, n=90):
    rng = random.Random(4)
    for name, words in (("ham", ham_words), ("spam", spam_words)):
        (pilot.mail / folder / name).mkdir(parents=True)
        for i in range(n):
            arrived = f"Received: from mx.example.com by mx.example.org; {i % 28 + 1} {('Jan', 'Feb', 'Mar', 'Apr')[i // 28]} 2026 12:00:00 +0000\r\n"
            body = " ".join(rng.choices(words, k=60))
            (pilot.mail / folder / name / f"{i}.eml").write_text(mail(f"Note {name} {i}", arrived, body), newline="")


def outcome(pilot, folder, **kwargs):
    done = pilot("run", "--rm", "-T", "trial", f"{folder}/ham", f"{folder}/spam", timeout=600)
    rates = dict(re.findall(r"^(by time|in turns|control) +[\d.]+% +([\d.]+)% ", done.stdout, re.MULTILINE))
    return done, {name: float(rate) for name, rate in rates.items()}


@pytest.fixture(scope="module")
def trial(pilot):
    write_mail(pilot, "different", SPAM, HAM)
    write_mail(pilot, "same", HAM, HAM)
    pilot.ok("up", "-d", "--wait", "trial-rspamd")
    yield pilot
    pilot.ok("rm", "-sfv", "trial-rspamd", "trial-redis")


def test_training_separates_different_mail(trial):
    done, rates = outcome(trial, "different")
    assert done.returncode == 0, done.stdout + done.stderr
    assert rates["by time"] >= 90 and rates["in turns"] >= 90 and rates["control"] <= 10, done.stdout
    assert re.search(r"^by time +45 +45 +0 +90$", done.stdout, re.MULTILINE), done.stdout


def test_training_cannot_separate_equal_mail(trial):
    done, rates = outcome(trial, "same")
    assert done.returncode == 0, done.stdout + done.stderr
    assert max(rates.values()) <= 20, done.stdout


def test_trial_is_isolated_and_the_pilot_learns_nothing(trial):
    targets = [("rspamd", 11333), ("rspamd", 11334), ("redis", 6379), ("trial-rspamd", 11333), ("trial-rspamd", 11334),
               ("trial-redis", 6379), ("157.180.118.77", 443)]
    reach = REACH.replace(re.search(r"targets = .*", REACH)[0], f"targets = {targets}")
    assert json.loads(trial.python("trial", reach)) == [
        "rspamd:11333", "trial-rspamd:11333", "trial-rspamd:11334", "trial-redis:6379"]
    assert json.loads(trial.python("evaluate", reach)) == ["rspamd:11333"]
    for service in ("trial-rspamd", "trial-redis"):
        assert trial("exec", "-T", service, "timeout", "3", "bash" if "rspamd" in service else "sh", "-c",
                     "exec 3<>/dev/tcp/157.180.118.77/443" if "rspamd" in service else "nc -z -w 2 157.180.118.77 443",
                     ).returncode != 0
    learned = trial.ok("exec", "-T", "trial-redis", "redis-cli", "--scan").split()
    assert any(key.startswith("RS") for key in learned)  # control
    assert not [key for key in trial.ok("exec", "-T", "redis", "redis-cli", "--scan").split() if key.startswith("RS")]
    config = json.loads(trial.ok("config", "--format", "json"))["services"]
    assert not [v for v in config["trial-redis"].get("volumes", []) + config["trial-rspamd"]["volumes"] if v["type"] == "volume"]


# ----- privacy --------------------------------------------------------------


def test_rspamd_keeps_no_message_content(pilot):
    """Not in Redis, not in its volume and not in any log, even after a clean stop."""
    marker = "zebrafink"
    raw = mail(
        f"{marker} subject",
        f"Received: from {marker}.example.com ([198.51.100.7]) by mx.example.org\r\n"
        + UNKNOWN_KEY.replace("d=", f"d={marker}."),
        f"{marker} text https://{marker}.example.com/login {marker}@example.net",
    ).replace("sender@", f"{marker}@").replace("u@example.org", f"{marker}@example.org").replace("Message-ID: <", f"Message-ID: <{marker}")
    assert pilot.symbols(raw)
    pilot.ok("stop", "rspamd")  # writes its history file, if there is one
    try:
        files = pilot.ok(
            "run", "--rm", "-T", "--no-deps", "--entrypoint", "bash", "rspamd", "-c",
            f"cd /var/lib/rspamd && ls symbols.cache && grep -rl {marker} . || true",
        ).split()
        assert files == ["symbols.cache"]  # the listing shows that the right place was searched
        # Rspamd compresses its history, so the key itself is what matters.
        keys = pilot.ok("exec", "-T", "redis", "redis-cli", "--scan").split()
        assert not [key for key in keys if "history" in key], keys
        assert pilot("exec", "-T", "redis", "grep", "-r", marker, "/data").returncode == 1
        logs = pilot.ok("logs", "--no-log-prefix")
        assert "Redis is starting" in logs and marker not in logs, [x for x in logs.splitlines() if marker in x][:3]
    finally:
        pilot.ok("up", "-d", "--wait", "rspamd")
