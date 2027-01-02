# SPDX-License-Identifier: AGPL-3.0-only
"""What `shadow` records over weeks."""

import json
import re
import time

import pytest
import test_imap_baseline as base
import test_observation as obs

f, IN, J = base.f, base.IN, base.J
s, loop = base.s, obs.loop
SECRET = "zebra"
DAY = 86400


def message(n, age=0, sender="a.example.org ([198.51.100.7])", body="x", received=True):
    when = time.strftime("%a, %d %b %Y %H:%M:%S +0000", time.gmtime(time.time() - age))
    line = f"Received: from {sender} by in.mx.example.net (x) with ESMTP id {n}; {when}\r\n" if received else ""
    return (
        f"Return-Path: <>\r\n{line}From: {SECRET} <{SECRET}@example.com>\r\nSubject: {SECRET} {n}\r\n"
        f"Message-ID: <{SECRET}@example.com>\r\nX-N: {n}\r\n\r\n{body}"
    ).encode()


def number(raw):
    return int(re.search(rb"X-N: (\d+)", raw)[1])


@pytest.fixture
def rspamd(monkeypatch):
    class Rspamd:
        alive, broken = True, set()
        asked = []

        def check(self, raw, user, url=None, sender=None):
            self.asked.append((number(raw), sender))
            if not self.alive or number(raw) in self.broken:
                return None
            n = float(number(raw))
            return (n + 5, {"BASE": n, "R_SPF_FAIL": 5.0}) if sender else (n, {"BASE": n, "NOTE": 0.0})

    fake = Rspamd()
    fake.asked, fake.broken = [], set()
    monkeypatch.setattr(f, "rspamd_check", fake.check)
    monkeypatch.setattr(f, "rspamd_alive", lambda: fake.alive)
    return fake


@pytest.fixture
def live(s, loop, rspamd):
    """An account under observation. `live()` runs cycles, mail arrives in between."""
    s.acc.mode, s.acc.provider_domains = "shadow", ("mx.example.net",)
    loop()
    s.m.bodies.clear()
    s.loop = loop
    return s


def rows(s):
    return {r["score"]: r for r in s.db.conn.execute("SELECT * FROM observations ORDER BY rowid")}


def move(s, uid, source, target):
    s.m.name = source
    s.m.move([uid], target)
    return s.m.idx


# ----- recording ------------------------------------------------------------


def test_both_variants_are_stored_with_their_symbols(live, rspamd):
    live.m.put(IN, message(3))
    live.m.put(IN, message(4, sender="odd"), flags=(b"\\Seen",))  # read before the service saw it
    live.loop()
    found = rows(live)
    assert json.loads(found[3]["symbols"]) == {"BASE": 3, "NOTE": 0}
    assert found[3]["sender_score"] == 8 and json.loads(found[3]["sender_symbols"]) == {"BASE": 3, "R_SPF_FAIL": 5}
    assert found[3]["sender_known"] == 1 and found[3]["null_sender"] == 1
    assert found[4]["sender_score"] is None and found[4]["sender_known"] == 0
    assert [n for n, _ in rspamd.asked] == [3, 3, 4]
    assert rspamd.asked[1][1] == f.Sender("198.51.100.7", "a.example.org", "<>")


def test_nothing_from_the_message_is_stored_or_logged(live, caplog):
    caplog.set_level("DEBUG")
    live.m.put(IN, message(20))
    live.m.put(J, message(21))
    live.loop(2)
    dump = "\n".join(live.db.conn.iterdump())
    assert len(live.db.conn.execute("SELECT * FROM observations").fetchall()) == 2  # control
    assert SECRET not in dump and "198.51.100" not in dump and SECRET not in caplog.text and "example.org" not in dump


def test_every_mail_is_scored_once(live, rspamd):
    for n in range(3):
        live.m.put(IN, message(n))
    live.loop(3)
    live.loop(2)  # restart
    assert sorted(n for n, _ in rspamd.asked) == [0, 0, 1, 1, 2, 2]
    assert len(live.m.bodies) == 3


def test_old_mail_is_left_alone(s, loop, rspamd):
    s.acc.mode = "shadow"
    s.db.conn.execute("DELETE FROM scan_bookmark")
    s.m.put(IN, message(1))
    s.m.put(J, message(2))
    loop(2)
    assert rows(s) == {} and rspamd.asked == []


def test_outage_is_made_up_for(live, rspamd):
    """However long it takes, and in the right order."""
    rspamd.alive = False
    for n in (1, 2):
        live.m.put(IN, message(n))
    live.loop(12)
    assert set(rows(live)) == {None}
    rspamd.alive = True
    live.loop()
    assert set(rows(live)) == {1, 2}


def test_single_failure_does_not_block_and_ends(live, rspamd):
    rspamd.broken = {1}
    live.m.put(IN, message(1))
    live.m.put(IN, message(2))
    live.loop()
    assert set(rows(live)) == {None, 2}
    live.loop(9)
    assert [n for n, _ in rspamd.asked].count(1) == 5


def test_single_failure_can_recover(live, rspamd):
    rspamd.broken = {1}
    live.m.put(IN, message(1))
    live.loop(2)
    rspamd.broken = set()
    live.loop(2)
    assert set(rows(live)) == {1}


def test_failed_second_variant_is_repeated_as_a_whole(live, rspamd, monkeypatch):
    fail = [True]
    monkeypatch.setattr(f, "rspamd_check", lambda raw, user, url=None, sender=None: (
        None if sender and fail and fail.pop() else (1.0, {})))
    live.m.put(IN, message(1))
    live.loop()
    assert set(rows(live)) == {None}
    live.loop()
    assert rows(live)[1]["sender_score"] == 1


def test_large_mail_is_counted_but_not_loaded(live, monkeypatch):
    monkeypatch.setattr(f, "MAX_FETCH_BYTES", 2000)
    live.m.put(IN, message(1, body="x" * 3000))
    live.loop(3)
    row, = rows(live).values()
    assert row["too_large"] == 1 and live.m.bodies == []


def test_scores_outlive_the_observation(live, monkeypatch):
    live.m.put(IN, message(1))
    live.loop()
    now = time.time()
    monkeypatch.setattr(f.time, "time", lambda: now + 90 * DAY)
    live.loop(2)
    assert set(rows(live)) == {1}
    monkeypatch.setattr(f.time, "time", lambda: now + 200 * DAY)
    live.loop(2)
    assert rows(live) == {}


# ----- what the user does ---------------------------------------------------


def label(row):
    return row["provider"], row["junk_at"] is not None


def test_spam_moved_by_the_user_and_spam_caught_by_the_provider(live):
    uid = live.m.put(IN, message(1))
    live.m.put(IN, message(2))
    live.m.put(J, message(3))
    live.loop(2, on_cycle=lambda n: n == 1 and move(live, uid, IN, J))
    found = list(live.db.conn.execute("SELECT * FROM observations ORDER BY arrived, rowid"))
    assert sorted(map(label, found)) == [(0, False), (0, True), (1, True)]
    assert label(rows(live)[1]) == (0, True) and label(rows(live)[2]) == (0, False)


def test_spam_stays_labelled_when_the_folder_is_emptied(live):
    uid = live.m.put(IN, message(1))
    live.loop()
    move(live, uid, IN, J)
    live.loop()
    live.m.box[J].clear()
    live.loop(2)
    assert label(rows(live)[1]) == (0, True)


def test_mail_taken_back_is_wanted(live, rspamd):
    uid = live.m.put(IN, message(1))
    live.loop()
    uid = move(live, uid, IN, J)
    live.loop()
    move(live, uid, J, IN)
    live.loop()
    assert label(rows(live)[1]) == (0, False) and len(rspamd.asked) == 2


def test_mail_rescued_from_the_provider_is_scored_late(live):
    uid = live.m.put(J, message(1))
    live.loop()
    move(live, uid, J, IN)
    live.loop()
    assert label(rows(live)[1]) == (1, False)


def test_mail_with_the_same_message_id_is_kept_apart(live):
    uid = live.m.put(IN, message(1))
    live.m.put(IN, message(2))
    live.loop()
    move(live, uid, IN, J)
    live.loop()
    assert label(rows(live)[1]) == (0, True) and label(rows(live)[2]) == (0, False)


def test_labels_are_right_after_an_outage_of_rspamd(live, rspamd):
    rspamd.alive = False
    uid = live.m.put(IN, message(1))
    live.m.put(J, message(2))
    live.loop()
    move(live, uid, IN, J)
    live.loop()
    rspamd.alive = True
    live.loop()
    assert label(rows(live)[1]) == (0, True) and label(rows(live)[2]) == (1, True)


@pytest.mark.parametrize(("age", "provider"), [(10 * 60, 1), (3 * 3600, None)])
def test_origin_is_unclear_after_an_outage_of_the_service(live, age, provider):
    """The user may have moved it before the service saw it in the inbox."""
    live.m.put(J, message(1, age=age))
    live.loop()
    assert label(rows(live)[1]) == (provider, True)


def test_time_of_observation_is_recorded(live):
    live.loop()
    assert [r["hour"] for r in live.db.conn.execute("SELECT hour FROM observed_hours")][-1] == int(time.time()) // 3600


def test_missing_junk_folder_is_reported_once_per_connection(live, caplog):
    del live.m.box[J]
    live.m.put(IN, message(1))
    live.loop(3)
    assert set(rows(live)) == {1} and live.connections == 2
    assert caplog.text.count("spam folder") == 1


def test_everything_stays_read_only(live):
    uid = live.m.put(IN, message(1))
    live.m.put(J, message(2))
    before = live.m.snapshot()
    live.loop(3)
    assert live.m.writes == [] and live.m.snapshot() == before and obs.learned(live) == []
    assert {c[0] for c in live.m.log} <= {"LOGIN", "LOGOUT", "LIST", "EXAMINE", "SEARCH", "FETCH", "IDLE", "DONE"}
    assert uid in live.m.box[IN]


def test_existing_database_gets_the_table(s):
    s.db.upsert_message("old@example.org", IN, "", "")
    s.db.conn.execute("DROP TABLE observations")
    f.init_db()
    assert s.db.conn.execute("SELECT * FROM observations").fetchall() == []
    assert s.db.get_message("old@example.org")
