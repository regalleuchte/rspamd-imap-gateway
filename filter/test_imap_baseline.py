# SPDX-License-Identifier: AGPL-3.0-only
"""Capture observed behavior at upstream 74e5955 with synthetic mail.

A passing characterization test may reproduce a bug. Replace the affected
expectation with a regression assertion when fixing that behavior.
"""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
import test_learn as helpers
from imapclient.exceptions import IMAPClientError

f, log = helpers.f, helpers.LOG
MID = "sample@example.org"
RAW = (
    b"Delivered-To: alias@example.org\r\nMessage-ID: <sample@example.org>\r\n"
    b"From: sender@example.org\r\nTo: u@example.com\r\nSubject: Example\r\n\r\nExample."
)
IN, J, T = "INBOX", "Junk", "Trash"


class Mail:
    """Small subset of IMAP. UID n:* includes the last UID even if n is larger.

    `log` records every command that reached the server, `writes` those that
    can change the mailbox. Opening a folder read-write counts as a write.
    """

    def __init__(self, names):
        self.box = {name: {} for name in names}
        self.subscribed = set(names)
        self.moves, self.bodies = [], []
        self.log, self.writes = [], []
        self.idx = 0

    def _record(self, command, *args, write=False):
        self.log.append((command, *args))
        if write:
            self.writes.append((command, *args))

    def snapshot(self):
        """Everything a user could notice: folders, subscriptions, UIDs, flags, bytes."""
        return {name: dict(box) for name, box in self.box.items()}, set(self.subscribed)

    def login(self, user, password):
        self._record("LOGIN")

    def logout(self):
        self._record("LOGOUT")

    def has_capability(self, name):
        return True

    def capabilities(self):
        return (b"IMAP4REV1", b"IDLE", b"MOVE")

    def list_folders(self):
        self._record("LIST")
        return [((), b"/", name) for name in self.box]

    def create_folder(self, name):
        self._record("CREATE", name, write=True)
        self.box[name] = {}

    def subscribe_folder(self, name):
        self._record("SUBSCRIBE", name, write=True)
        self.subscribed.add(name)

    def add_flags(self, uid, flags):
        self._record("STORE", self.name, uid, write=True)
        data, old, day = self.box[self.name][uid]
        self.box[self.name][uid] = (data, (*old, *flags), day)

    def idle(self):
        self._record("IDLE")

    def idle_check(self, timeout=None):
        return [(1, b"EXISTS")]

    def idle_done(self):
        self._record("DONE")

    def put(self, name, data=RAW, flags=(), age=0):
        self.idx += 1
        self.box[name][self.idx] = (data, flags, date.today() - timedelta(days=age))
        return self.idx

    def select_folder(self, name, readonly=False):
        self._record("EXAMINE" if readonly else "SELECT", name, write=not readonly)
        if name not in self.box:
            raise IMAPClientError(f"no such folder: {name}")
        self.name = name
        return {b"UIDVALIDITY": 100, b"UIDNEXT": self.idx + 1, b"EXISTS": len(self.box[name])}

    def search(self, keys):
        self._record("SEARCH", self.name)
        box = self.box[self.name]
        ids = sorted(box)
        if "UID" in keys and ids:
            lo = int(keys[-1].split(":")[0])
            ids = [uid for uid in ids if uid >= min(lo, max(ids))]
        if "UNSEEN" in keys:
            ids = [uid for uid in ids if b"\\Seen" not in box[uid][1]]
        if keys[0] == "HEADER":
            ids = [uid for uid in ids if keys[-1].encode() in box[uid][0]]
        if keys[0] == "BEFORE":
            cutoff = datetime.strptime(keys[1], "%d-%b-%Y").date()
            ids = [uid for uid in ids if box[uid][2] < cutoff]
        return ids

    def fetch(self, ids, fields):
        self._record("FETCH", self.name, *fields)
        out = {}
        for uid in ids:
            if uid not in self.box[self.name]:
                continue
            data, flags, _ = self.box[self.name][uid]
            out[uid] = {b"FLAGS": flags}
            if b"RFC822.SIZE" in fields:
                out[uid][b"RFC822.SIZE"] = len(data)
            if b"BODY.PEEK[]" in fields:
                self.bodies.append((self.name, uid))
                out[uid][b"BODY[]"] = data
            elif b"BODY.PEEK[HEADER]" in fields:
                out[uid][b"BODY[HEADER]"] = data.split(b"\r\n\r\n")[0] + b"\r\n\r\n"
            elif fields[0].startswith(b"BODY.PEEK[HEADER"):
                out[uid][b"BODY[HEADER.FIELDS (MESSAGE-ID)]"] = data
        return out

    def move(self, ids, target):
        self._record("MOVE", self.name, target, write=True)
        for uid in ids:
            self.idx += 1
            self.box[target][self.idx] = self.box[self.name].pop(uid)
            self.moves.append((self.name, target))


@pytest.fixture
def s(tmp_path, monkeypatch):
    acc = helpers._mk_account()
    db = helpers._mk_db(tmp_path)
    fm = f.build_folder_map(acc, "/")
    m = Mail(fm.values())
    calls = []
    state = SimpleNamespace(
        acc=acc, db=db, fm=fm, m=m, calls=calls, status=200, score=1
    )

    def post(url, data, headers, **kw):
        calls.append((url.split("/")[-1], data, headers))
        return SimpleNamespace(
            status_code=state.status,
            raise_for_status=lambda: None,
            json=lambda: {"score": state.score},
            text="",
        )

    monkeypatch.setattr(f.requests, "post", post)
    state.run = lambda fn: fn(m, db, log, acc, fm)
    state.run(f.scan_inbox)
    yield state
    db.close()


def test_zero_retention_disables_both_sweeps(s):
    s.acc.junk_retention_days = s.acc.trained_retention_days = 0
    for name in [J, s.acc.trained_ham, s.acc.trained_spam]:
        s.m.put(name, age=90)
    s.run(f.retention_sweep)
    assert not s.m.moves


def test_active_mode_trains_and_sweeps_the_old_copy(s):
    s.m.put(s.acc.ham_train, age=90)
    s.run(f.drain_train_ham)
    s.run(f.retention_sweep)
    assert [c[0] for c in s.calls] == ["learnham"]
    assert s.m.moves == [(s.acc.ham_train, s.acc.trained_ham), (s.acc.trained_ham, T)]


def test_disabled_learning_also_disables_train_folders(s):
    s.acc.learn_from_moves = False
    s.m.put(s.acc.spam_train)
    s.run(f.drain_train_spam)
    assert not s.m.moves and not s.calls


def test_direct_to_junk_is_not_spam_feedback(s):
    s.m.put(J, flags=(b"$Junk",))
    s.run(f.poll_junk)
    assert not s.calls and not s.db.get_message(MID)["pending_learn"]


def test_external_move_of_seen_inbox_item_triggers_training(s):
    uid = s.m.put(IN)
    s.run(f.scan_inbox)
    s.m.move([uid], J)
    s.run(f.poll_junk)
    assert s.db.get_message(MID)["pending_learn"] == "spam"
    s.acc.learn_grace_seconds = 0
    s.run(f.poll_junk)
    assert [c[0] for c in s.calls] == ["checkv2", "learnspam"]


def test_own_move_excluded_and_return_trains_ham(s):
    s.acc.mode, s.acc.move_grace_seconds, s.score = "move", 0, 12
    s.m.put(IN)
    s.run(f.scan_inbox)
    s.run(f.execute_due_moves)
    s.run(f.poll_junk)
    assert s.m.moves == [(IN, J)] and not s.db.get_message(MID)["pending_learn"]
    s.m.box[J].clear()
    s.m.put(IN, flags=(b"\\Seen", b"$NotJunk"))
    s.run(f.scan_inbox)
    assert [c[0] for c in s.calls] == ["checkv2", "learnham"]


def test_declined_spam_blocks_explicit_ham_issue_4(s):
    s.status = 204
    s.m.put(s.acc.spam_train)
    s.run(f.drain_train_spam)
    s.status = 200
    s.m.put(s.acc.ham_train)
    s.run(f.drain_train_ham)
    assert [c[0] for c in s.calls] == ["learnspam"]
    assert s.db.get_message(MID)["learned_as"] == "unlearnable"
    assert s.m.moves[-1] == (s.acc.ham_train, s.acc.trained_ham)


def test_same_identity_inputs_issue_2(s):
    s.acc.bayes_user = "pool@example.org"
    s.m.put(IN)
    s.run(f.scan_inbox)
    s.m.put(s.acc.ham_train)
    s.run(f.drain_train_ham)
    scan, learn = s.calls
    assert scan[2]["Deliver-To"] == learn[2]["Deliver-To"] == b"pool@example.org"
    assert scan[1] == learn[1] == RAW


def test_already_read_and_missing_id_not_scored(s):
    s.m.put(IN, flags=(b"\\Seen",))
    s.m.put(IN, RAW.replace(b"Message-ID:", b"X-Id:"))
    s.run(f.scan_inbox)
    assert not s.calls


def test_failed_scan_behind_newer_uid_not_retried(s):
    s.score = None
    s.m.put(IN)
    s.m.put(IN, RAW.replace(b"sample@", b"second@"))
    s.run(f.scan_inbox)
    s.score = 1
    s.run(f.scan_inbox)
    assert s.db.get_message(MID)["our_score"] is None
    assert s.db.get_message("second@example.org")["our_score"] == 1


def test_last_existing_uid_can_be_scored_on_second_pass(s):
    s.m.put(IN)
    s.db.conn.execute("DELETE FROM scan_bookmark")
    s.run(f.scan_inbox)
    assert not s.calls
    s.run(f.scan_inbox)
    assert s.calls[0][0] == "checkv2"


def test_repeated_full_fetch_of_unchanged_junk(s):
    uid = s.m.put(J)
    s.run(f.poll_junk)
    s.run(f.poll_junk)
    assert s.m.bodies == [(J, uid), (J, uid)]


def test_new_copy_with_known_id_teaches_ham_after_junk_was_emptied(s):
    """State is keyed by Message-ID, so a second spam copy looks like a user revert."""
    s.acc.mode, s.acc.move_grace_seconds, s.score = "move", 0, 12
    s.acc.learn_grace_seconds = 0
    s.m.put(IN)
    s.run(f.scan_inbox)
    s.run(f.execute_due_moves)
    s.run(f.poll_junk)
    s.m.box[J].clear()
    s.m.put(IN)
    s.run(f.scan_inbox)
    s.run(f.poll_junk)
    assert [c[0] for c in s.calls] == ["checkv2", "learnham"]
    assert len(s.m.box[IN]) == 1
