# SPDX-License-Identifier: AGPL-3.0-only
"""Observation mode (`shadow`) must not change the mailbox or train.

These tests run the real account loop against the synthetic mailbox from
test_imap_baseline. Both Rspamd endpoints are stubbed.
"""

import ssl

import pytest
import test_imap_baseline as base
import yaml
from imapclient import IMAPClient

f, IN, J, T, RAW = base.f, base.IN, base.J, base.T, base.RAW
s = base.s  # the shared fixture


def mail(n):
    return RAW.replace(b"sample@", b"m%d@" % n)


def events(s):
    return [r["event"] for r in s.db.conn.execute("SELECT event FROM events ORDER BY id")]


def learned(s):
    return [c[0] for c in s.calls if c[0].startswith("learn")]


@pytest.fixture
def loop(s, monkeypatch):
    """Run the account loop for a number of cycles, then shut it down.

    Every periodic step is due in every cycle. `on_cycle(n)` runs while the
    client idles after cycle n and may raise to simulate a lost connection.
    """
    s.acc.junk_poll_interval = s.acc.retention_check_interval = 0
    s.connections = 0
    monkeypatch.setattr(f, "RECONNECT_MIN_BACKOFF", 0)
    monkeypatch.setattr(f.time, "sleep", lambda _: f.SHUTDOWN.set())

    def connect(*args, **kwargs):
        s.connections += 1
        s.connect_args = kwargs
        if s.connections > 20:
            f.SHUTDOWN.set()
        return s.m

    monkeypatch.setattr(f, "IMAPClient", connect)

    def run(cycles=1, on_cycle=lambda n: None):
        done = 0

        def idle_check(timeout=None):
            nonlocal done
            done += 1
            if done >= cycles:
                f.SHUTDOWN.set()
            on_cycle(done)
            return [(1, b"EXISTS")]

        s.m.idle_check = idle_check
        s.m.log.clear()
        s.m.writes.clear()
        f.SHUTDOWN.clear()
        try:
            f.account_loop(s.acc)
        finally:
            f.SHUTDOWN.clear()
        assert done == cycles, events(s)

    return run


def test_policy_comes_from_the_mode_alone(s):
    for mode in ("flag", "move"):
        s.acc.mode = mode
        assert s.acc.policy == f.Policy(mailbox_writes=True, learn=True)
    s.acc.mode, s.acc.learn_from_moves = "shadow", True
    assert s.acc.policy == f.Policy(mailbox_writes=False, learn=False)
    s.acc.mode = "unknown"
    assert s.acc.policy == f.Policy(mailbox_writes=False, learn=False)


def test_shadow_needs_only_an_inbox(s, loop):
    s.acc.mode = "shadow"
    s.m.box, s.m.subscribed = {IN: {}}, {IN}
    s.m.put(IN)
    before = s.m.snapshot()
    loop()
    assert s.m.writes == [] and s.m.snapshot() == before
    assert s.db.get_message(base.MID)["our_score"] == 1


def test_active_mode_still_creates_training_folders(s, loop):
    s.m.box, s.m.subscribed = {IN: {}, J: {}, T: {}}, {IN, J, T}
    loop()
    assert s.acc.ham_train in s.m.box and s.acc.ham_train in s.m.subscribed


def test_shadow_ignores_a_return_to_inbox(s, loop):
    """A row from an earlier active run looks like a user correction."""
    s.acc.mode = "shadow"
    s.db.upsert_message(base.MID, J, "sender@example.org", "Example")
    s.m.put(IN, flags=(b"\\Seen", b"$NotJunk"))
    loop(2)
    assert learned(s) == [] and s.db.get_message(base.MID)["pending_learn"] is None


def test_shadow_does_not_queue_a_move_to_junk_for_learning(s, loop):
    s.acc.mode = "shadow"
    uid = s.m.put(IN)
    loop(2, on_cycle=lambda n: n == 1 and s.m.move([uid], J))
    assert learned(s) == [] and s.db.get_message(base.MID)["pending_learn"] is None


def test_shadow_leaves_old_junk_in_place(s, loop):
    """Was a baseline defect: the sweep ran in shadow, even without learning."""
    s.acc.mode, s.acc.learn_from_moves = "shadow", False
    s.m.put(J, age=21)
    before = s.m.snapshot()
    loop(2)
    assert s.m.writes == [] and s.m.snapshot() == before


def test_shadow_leaves_training_copies_in_place(s, loop):
    """Was a baseline defect: shadow trained the copy and then moved it twice."""
    s.acc.mode = "shadow"
    s.m.put(s.acc.ham_train, age=90)
    s.m.put(s.acc.spam_train, mail(2), age=90)
    before = s.m.snapshot()
    loop(2)
    assert s.m.writes == [] and s.m.snapshot() == before
    assert learned(s) == []


# ----- second layer: a forgotten call site must fail, not write ------------


@pytest.mark.parametrize("kind", ["spam", "ham"])
def test_learn_call_refuses_before_any_request(s, kind):
    s.calls.clear()
    with pytest.raises(f.ObservationViolation):
        f.rspamd_learn(RAW, kind, user="u@example.com", policy=f.OBSERVE)
    assert s.calls == []


def test_learn_call_needs_a_policy(s):
    with pytest.raises(TypeError):
        f.rspamd_learn(RAW, "spam", user="u@example.com")


def test_learning_helper_refuses_in_shadow(s):
    s.acc.mode = "shadow"
    s.m.put(s.acc.spam_train)
    with pytest.raises(f.ObservationViolation):
        s.run(f.drain_train_spam)
    assert learned(s) == [] and s.m.moves == []


def test_violation_is_recorded_and_backs_off(s, loop, monkeypatch):
    """A forgotten call site must neither pass silently nor reconnect in a tight loop."""
    s.acc.mode = "shadow"
    s.m.put(IN)
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == f.RECONNECT_MAX_BACKOFF:
            f.SHUTDOWN.set()

    monkeypatch.setattr(f.time, "sleep", sleep)
    monkeypatch.setattr(
        f, "scan_inbox", lambda *a: f.rspamd_learn(RAW, "spam", "u", policy=s.acc.policy)
    )
    loop(0)
    assert "observation_violation" in events(s) and learned(s) == []
    assert s.connections == 1 and len(slept) == f.RECONNECT_MAX_BACKOFF


ALLOWED = {
    "login", "logout", "has_capability", "list_folders", "select_folder",
    "search", "fetch", "idle", "idle_check", "idle_done",
}


@pytest.fixture
def guard(s):
    s.m.log.clear()
    s.m.writes.clear()
    return f.ReadOnlyClient(s.m)


def test_guard_refuses_everything_not_listed(guard):
    """Checked against the real client, so new library methods are refused too."""
    public = {n for n in dir(IMAPClient) if not n.startswith("_") and callable(getattr(IMAPClient, n))}
    assert ALLOWED < public and {"move", "append", "expunge", "add_flags"} < public
    for name in (public - ALLOWED) | {"_imap", "_raw_command"}:
        with pytest.raises(f.ObservationViolation):
            getattr(guard, name)


def test_guard_opens_folders_read_only(s, guard):
    for call in (lambda: guard.select_folder(IN), lambda: guard.select_folder(IN, readonly=False)):
        with pytest.raises(f.ObservationViolation):
            call()
    assert s.m.log == []
    guard.select_folder(IN, readonly=True)
    assert s.m.log == [("EXAMINE", IN)]


@pytest.mark.parametrize("item", [
    b"BODY[]", "BODY[TEXT]", b"body[]", "RFC822", b"RFC822.TEXT",
    b"BODY.PEEK[] BODY[]", b"FLAGS BODY[]", b"BODY.PEEK[]\r\nX",
])
def test_guard_refuses_fetches_that_could_mark_mail(s, guard, item):
    with pytest.raises(f.ObservationViolation):
        guard.fetch([1], [b"FLAGS", item])
    with pytest.raises(f.ObservationViolation):
        guard.fetch([1], item)
    assert s.m.log == []


def test_guard_allows_peeking(s, guard):
    uid = s.m.put(IN)
    guard.select_folder(IN, readonly=True)
    items = [b"BODY.PEEK[]", b"FLAGS", b"INTERNALDATE"]
    assert guard.fetch([uid], items)[uid][b"BODY[]"] == RAW
    guard.fetch([uid], [b"BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)]"])


@pytest.mark.parametrize("step", [
    "drain_train_spam", "drain_train_ham", "poll_junk", "retention_sweep",
])
def test_forgotten_step_is_stopped_in_the_loop(s, loop, monkeypatch, step):
    """Simulate a missing policy check by calling a writing step from the scan."""
    s.acc.mode = "shadow"
    s.acc.junk_retention_days = 1
    s.m.put(J, age=21)
    s.m.put(s.acc.spam_train, mail(2))
    s.m.put(s.acc.ham_train, mail(3))
    before = s.m.snapshot()
    monkeypatch.setattr(f, "RECONNECT_MAX_BACKOFF", 1)
    monkeypatch.setattr(f, "scan_inbox", lambda *a: getattr(f, step)(*a[:5]))
    loop(0)
    assert "observation_violation" in events(s)
    assert s.m.writes == [] and s.m.snapshot() == before and learned(s) == []


def test_active_mode_gets_the_plain_client(s, loop):
    s.acc.mode = "flag"
    s.score = 12
    uid = s.m.put(IN)
    loop()
    assert ("STORE", IN, uid) in s.m.writes


# ----- transport ----------------------------------------------------------


def write_config(tmp_path, **extra):
    account = dict(name="a", user="u@example.org", password="x", imap_host="imap.example.org")
    path = tmp_path / "accounts.yml"
    path.write_text(yaml.safe_dump({"accounts": [{**account, **extra}]}))
    return path


@pytest.mark.parametrize("mode", ["shadow", "flag", "move"])
def test_plaintext_login_is_rejected(tmp_path, mode):
    with pytest.raises(SystemExit, match="ssl"):
        f.load_accounts(write_config(tmp_path, mode=mode, ssl=False))
    assert f.load_accounts(write_config(tmp_path, mode=mode))[0].ssl is True


def test_connection_uses_verified_tls(s, loop):
    s.acc.ssl = False  # even if validation was bypassed
    loop()
    context = s.connect_args["ssl_context"]
    assert s.connect_args["ssl"] is True
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
