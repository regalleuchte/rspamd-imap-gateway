# SPDX-License-Identifier: AGPL-3.0-only
"""What `shadow` records over weeks, and the review of it."""

import json
import re
import sqlite3
import time

import pytest
import test_imap_baseline as base
import test_observation as obs

import evaluate as cli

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


# ----- review ---------------------------------------------------------------


@pytest.fixture
def review(s, capsys, monkeypatch):
    """Fill the table for a period that began 30 days ago."""
    now = int(time.time())
    s.db.enter_mode("shadow")
    s.db.conn.execute("UPDATE account_mode SET since=?", (now - 30 * DAY,))
    monkeypatch.setattr(cli, "DB_PATH", f.DB_PATH)
    monkeypatch.setattr(f, "IMAPClient", lambda *a, **k: pytest.fail("the review must not connect"))

    def add(n, score, sender=None, spam=False, provider=False, age=10.0, late=0, **more):
        values = {
            "account": s.acc.name, "mail": f"{n}-{spam}-{provider}-{age}-{len(more)}", "uidvalidity": 1, "uid": n,
            "arrived": now - int(age * DAY), "scored_at": None if score is None else now - int(age * DAY) + late,
            "tries": 1, "provider": None if provider is None else int(provider), "junk_at": now if spam else None, "score": score,
            "symbols": json.dumps({"RCVD_NO_TLS_LAST": 0.1}) if score is not None else None,
            "sender_known": int(sender is not None), "sender_score": sender, "null_sender": int(spam),
            "sender_symbols": json.dumps({}) if sender is not None else None, **more}
        s.db.conn.execute(f"INSERT INTO observations({','.join(values)}) VALUES({','.join('?' * len(values))})",
                          list(values.values()))

    def run(name=None):
        before = list(s.db.conn.iterdump())
        code = cli.main(["review", name or s.acc.name])
        assert list(s.db.conn.iterdump()) == before
        return code, *capsys.readouterr()

    run.add = add
    return run


def test_review_compares_both_variants(review):
    for n in range(500):
        review.add(n, 1.0, 1.0)
    for n in range(40):
        review.add(n, 3.0 if n < 10 else 0.0, 6.0 if n < 24 else 0.0, spam=True)
    code, out, _ = review()
    assert code == 0
    assert re.search(r"^without sender +1\.5 +0 +10 of 40 +25\.0%$", out, re.MULTILINE)
    assert re.search(r"^with sender +1\.5 +0 +24 of 40 +60\.0%$", out, re.MULTILINE)
    assert "Result that counts: 60.0%, with sender" in out


def test_message_without_clear_sender_counts_with_its_only_score(review):
    for n in range(500):
        review.add(n, 1.0)
    for n in range(30):
        review.add(n, 5.0, spam=True)
    assert "Result that counts: 100.0%" in review()[1]


@pytest.mark.parametrize(("ham", "spam"), [(499, 30), (500, 29)])
def test_too_few_messages_give_no_result(review, ham, spam):
    for n in range(ham):
        review.add(n, 1.0, 1.0)
    for n in range(spam):
        review.add(n, 5.0, 5.0, spam=True)
    code, out, _ = review()
    assert code == 0 and "Result that counts" not in out and "No result yet" in out


def test_only_the_right_messages_count(review):
    review.add(1, 1.0, 1.0)
    review.add(2, 5.0, 5.0, spam=True, late=2 * 3600)
    review.add(3, 9.0, 9.0, age=1)  # the user may not have sorted it yet
    review.add(4, 9.0, 9.0, age=40)  # older than the observation
    review.add(5, None, spam=True, provider=True)
    review.add(6, 2.0, 2.0, provider=True)  # rescued
    review.add(7, None)
    review.add(8, None, spam=True, too_large=1)
    out = review()[1]
    line = {x.split()[0]: x.split()[1:5] for x in out.splitlines() if x.startswith(("ham ", "spam "))}
    assert line["ham"] == ["2", "1", "0", "1"] and line["spam"] == ["2", "1", "1", "0"]
    assert "Put into the spam folder by the provider: 1, taken back by the user: 1" in out
    assert "Recorded so far: 8 messages, 5 scored, 5 with sender, 3 in the spam folder" in out
    assert "Scored more than an hour late: 1" in out
    assert "Left out: 1 from the last 3 days, 1 older than the observation" in out


def test_spam_of_unclear_origin_is_shown_but_not_counted(review):
    review.add(1, 9.0, 9.0, spam=True, provider=None)
    out = review()[1]
    assert "not counted: 1" in out and "there are 0 and 0" in out


def test_hours_without_observation(review, s):
    hour = int(time.time()) // 3600
    s.db.conn.executemany("INSERT INTO observed_hours VALUES(?,?)", [(s.acc.name, hour - n) for n in range(0, 700)])
    assert "Hours without observation: 21 of 721" in review()[1]


def test_review_of_an_unknown_account(review):
    assert review("other")[0] == 2


def test_review_of_an_active_account(review, s):
    """Its stored scores are not an observation that is still going on."""
    s.db.enter_mode("move")
    assert review()[0] == 2


def test_review_without_a_database(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "DB_PATH", tmp_path / "none.db")
    assert cli.main(["review", "a"]) == 2 and not (tmp_path / "none.db").exists()


def test_review_cannot_write(s, monkeypatch):
    opened = []
    connect = sqlite3.connect
    monkeypatch.setattr(cli.sqlite3, "connect", lambda *a, **k: opened.append(connect(*a, **k)) or opened[-1])
    s.db.enter_mode("shadow")
    monkeypatch.setattr(cli, "DB_PATH", f.DB_PATH)
    monkeypatch.setattr(cli, "report_review", lambda *a: opened[-1].execute("DELETE FROM observations"))
    assert cli.main(["review", s.acc.name]) == 3
