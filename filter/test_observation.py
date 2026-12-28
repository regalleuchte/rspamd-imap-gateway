# SPDX-License-Identifier: AGPL-3.0-only
"""Observation mode (`shadow`) must not change the mailbox or train.

These tests run the real account loop against the synthetic mailbox from
test_imap_baseline. Both Rspamd endpoints are stubbed.
"""

import pytest
import test_imap_baseline as base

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
