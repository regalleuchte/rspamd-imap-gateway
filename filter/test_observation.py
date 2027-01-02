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


def scored(s):
    """Scores that observation recorded, in the order of arrival in the folder."""
    return [r["score"] for r in s.db.conn.execute("SELECT score FROM observations ORDER BY rowid")]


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
    assert scored(s) == [1]


def test_active_mode_still_creates_training_folders(s, loop):
    s.m.box, s.m.subscribed = {IN: {}, J: {}, T: {}}, {IN, J, T}
    loop()
    assert s.acc.ham_train in s.m.box and s.acc.ham_train in s.m.subscribed


def test_shadow_ignores_a_return_to_inbox(s, loop):
    """A row from an earlier active run looks like a user correction."""
    s.acc.mode = "shadow"
    s.db.upsert_message(base.MID, J, "sender@example.org", "Example")
    s.m.put(IN, flags=(b"\\Seen", b"$NotJunk"))
    # Directly as well: at startup the stored folder is cleared anyway.
    f.observe(s.m, s.db, base.log, s.acc, s.fm, f.AccountState())
    loop(2)
    row = s.db.get_message(base.MID)
    assert scored(s) == [1]
    assert learned(s) == [] and row["pending_learn"] is None and "pending_ham" not in events(s)


def test_shadow_does_not_queue_a_move_to_junk_for_learning(s, loop):
    s.acc.mode = "shadow"
    uid = s.m.put(IN)
    loop(2, on_cycle=lambda n: n == 1 and s.m.move([uid], J))
    assert scored(s) == [1] and learned(s) == [] and s.db.get_message(base.MID) is None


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
        f, "observe", lambda *a: f.rspamd_learn(RAW, "spam", "u", policy=s.acc.policy)
    )
    loop(0)
    assert "observation_violation" in events(s) and learned(s) == []
    assert s.connections == 1 and len(slept) == f.RECONNECT_MAX_BACKOFF


ALLOWED = {
    "login", "logout", "has_capability", "list_folders", "select_folder",
    "search", "fetch", "idle", "idle_check", "idle_done", "capabilities",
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
    monkeypatch.setattr(f, "observe", lambda *a: getattr(f, step)(*a[:5]))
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


# ----- old jobs and mode changes ------------------------------------------


def seed_jobs(s):
    """A due move, a due spam learn and a due ham learn from an earlier run."""
    move, spam, ham = s.m.put(IN, mail(1)), s.m.put(J, mail(2)), s.m.put(IN, mail(3))
    s.db.add_pending_move(100, move, "m1@example.org")
    s.db.conn.execute("UPDATE pending_move SET flag_at=1")
    s.db.upsert_message("m1@example.org", IN, "sender@example.org", "Example")
    for msgid, folder, kind in (("m2@example.org", J, "spam"), ("m3@example.org", IN, "ham")):
        s.db.upsert_message(msgid, folder, "sender@example.org", "Example")
        s.db.update_message(msgid, pending_learn=kind, pending_learn_at=1)
    # Scored above the threshold, as a move recorded by the service would be.
    s.db.conn.execute("UPDATE messages SET our_score=12")
    s.db.set_scan_bookmark(IN, 100, ham)
    return move, spam, ham


def jobs(s):
    moves = s.db.conn.execute("SELECT COUNT(*) FROM pending_move").fetchone()[0]
    learns = s.db.conn.execute("SELECT COUNT(*) FROM messages WHERE pending_learn IS NOT NULL")
    return moves + learns.fetchone()[0]


def quarantined(s):
    return sorted(r[0] for r in s.db.conn.execute("SELECT kind FROM quarantined_intent"))


@pytest.fixture
def due(s):
    s.acc.learn_grace_seconds = s.acc.move_grace_seconds = 0
    s.score = 12
    return s


def test_active_mode_executes_its_own_due_jobs(due, loop):
    """Control: without a mode change the seeded jobs are real."""
    s = due
    s.db.enter_mode("move")
    move, *_ = seed_jobs(s)
    loop()
    assert s.m.moves == [(IN, J)] and sorted(learned(s)) == ["learnham", "learnspam"]


@pytest.mark.parametrize("before", ["move", None])
def test_shadow_quarantines_old_jobs_for_good(due, loop, before):
    s = due
    if before:
        s.db.enter_mode(before)
    seed_jobs(s)
    state = s.m.snapshot()
    s.acc.mode = "shadow"
    loop()
    assert jobs(s) == 0 and quarantined(s) == ["learn_ham", "learn_spam", "move"]
    s.acc.mode = "move"
    loop(2)
    assert s.m.snapshot() == state and s.m.moves == [] and learned(s) == []


@pytest.mark.parametrize("before, after", [("move", "flag"), ("shadow", "move"), (None, "move")])
def test_mode_change_never_runs_older_jobs(due, loop, before, after):
    s = due
    if before:
        s.db.enter_mode(before)
    seed_jobs(s)
    s.acc.mode = after
    loop(2)
    assert jobs(s) == 0 and s.m.moves == [] and learned(s) == []


def test_restart_in_the_same_active_mode_keeps_jobs(s):
    s.db.enter_mode("move")
    seed_jobs(s)
    s.db.enter_mode("move")
    assert jobs(s) == 3 and quarantined(s) == []


def test_moves_seen_by_shadow_are_not_learned_later(due, loop):
    """The stored folder must not turn into feedback after a mode change."""
    s = due
    s.acc.mode = "shadow"
    to_junk = s.m.put(IN, mail(1))
    back = s.m.put(J, mail(2))
    s.db.enter_mode("move")
    s.db.upsert_message("m2@example.org", J, "sender@example.org", "Example")

    def user(n):
        if n == 1:
            s.m.name = IN
            s.m.move([to_junk], J)
            s.m.name = J
            s.m.move([back], IN)

    loop(2, on_cycle=user)
    s.m.moves.clear()
    s.acc.mode = "move"
    loop(2)
    assert learned(s) == [] and jobs(s) == 0 and s.m.moves == []


def test_quarantine_is_atomic(s, monkeypatch):
    s.db.enter_mode("move")
    seed_jobs(s)

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(s.db, "log_event", fail)
    with pytest.raises(RuntimeError):
        s.db.enter_mode("shadow")
    assert jobs(s) == 3 and quarantined(s) == []


def test_existing_database_gets_the_new_tables(s):
    s.db.conn.execute("DROP TABLE account_mode")
    s.db.conn.execute("DROP TABLE quarantined_intent")
    f.init_db()
    s.db.enter_mode("shadow")


def test_accounts_do_not_share_quarantine(s):
    s.db.enter_mode("move")
    seed_jobs(s)
    other = f.Db("other")
    try:
        other.enter_mode("shadow")
    finally:
        other.close()
    assert jobs(s) == 3 and quarantined(s) == []


# ----- retention defaults -------------------------------------------------


def test_retention_is_off_by_default(tmp_path, monkeypatch):
    for name in f._ENV_DEFAULT_OVERRIDES.values():
        monkeypatch.delenv(name, raising=False)
    acc = f.load_accounts(write_config(tmp_path, mode="move"))[0]
    assert acc.junk_retention_days == acc.trained_retention_days == 0


def test_enabled_retention_warns_in_active_mode_only(s, loop, caplog):
    s.acc.junk_retention_days, s.acc.trained_retention_days = 10, 0
    s.m.put(J, age=21)
    loop()
    assert s.m.moves == [(J, T)] and "retention is enabled" in caplog.text
    caplog.clear()
    s.acc.mode = "shadow"
    loop()
    assert "retention is enabled" not in caplog.text
