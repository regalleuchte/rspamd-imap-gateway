# SPDX-License-Identifier: AGPL-3.0-only
"""M1 acceptance: two cycles, a lost connection, a restart and a mode change.

The first test uses the synthetic mailbox. The second runs the real IMAP
library against a loopback server and checks the commands on the wire.
"""

import socketserver
import threading

import imapclient
import pytest
import test_imap_baseline as base
import test_observation as obs

f, IN, J, T = base.f, base.IN, base.J, base.T
s, loop, mail = base.s, obs.loop, obs.mail

READ_ONLY = {"LOGIN", "LOGOUT", "LIST", "EXAMINE", "SEARCH", "FETCH", "IDLE", "DONE"}


@pytest.fixture
def populated(s, monkeypatch):
    """Everything that made the baseline write, with the most eager settings."""
    acc = s.acc
    acc.mode = "shadow"
    acc.learn_grace_seconds = acc.move_grace_seconds = 0
    acc.junk_retention_days = acc.trained_retention_days = 1
    del s.m.box[acc.trained_ham]  # a missing optional folder
    s.m.subscribed.discard(acc.trained_ham)

    s.m.put(J, mail(1), age=90)
    s.m.put(acc.spam_train, mail(2), age=90)
    s.db.enter_mode("move")
    obs.seed_jobs(s)  # due move, pending spam and ham learns
    s.m.put(IN, mail(10))
    s.m.put(IN, mail(11), flags=(b"\\Seen", b"\\Flagged"))
    s.m.put(IN, mail(12))  # its scan fails
    s.m.put(IN, mail(13))

    def check(raw, *args, **kwargs):
        s.calls.append(("checkv2", raw, {}))
        return None if b"m12@" in raw else (12.0, {})

    monkeypatch.setattr(f, "rspamd_check", check)
    monkeypatch.setattr(f, "rspamd_alive", lambda: True)
    return s


def test_observation_leaves_no_trace_and_nothing_to_replay(populated, loop):
    s = populated
    before = s.m.snapshot()

    def connection_lost(n):
        if n == 2:
            raise OSError("connection reset")

    loop(3, on_cycle=connection_lost)
    assert s.connections == 2 and "conn_error" in obs.events(s)
    assert {c[0] for c in s.m.log} <= READ_ONLY
    loop(2)  # restart with the same database
    assert {c[0] for c in s.m.log} <= READ_ONLY

    assert s.m.writes == [] and s.m.snapshot() == before
    assert obs.learned(s) == [] and obs.jobs(s) == 0
    assert "observation_violation" not in obs.events(s)
    assert obs.scored(s) == [12, 12, None, 12]

    # Switch to an active mode. Nothing seen by shadow may move or train.
    # Only the copy in the training folder, a request by the user, is executed.
    s.acc.mode = "move"
    s.acc.junk_retention_days = s.acc.trained_retention_days = 0
    loop(3)
    assert s.m.moves == [(s.acc.spam_train, s.acc.trained_spam)]
    assert obs.learned(s) == ["learnspam"]
    folders, _ = s.m.snapshot()
    assert folders[IN] == before[0][IN] and folders[J] == before[0][J]

    # Control: new spam under the active mode is moved.
    s.m.put(IN, mail(20))
    loop(2)
    assert s.m.moves[-1] == (IN, J)


# ----- on the wire --------------------------------------------------------


class WireServer(socketserver.ThreadingTCPServer):
    """Just enough IMAP for one inbox. Records every command line it receives."""

    allow_reuse_address = daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), WireHandler)
        self.lines, self.on_idle = [], lambda: None
        self.mail = {1: mail(1)}


class WireHandler(socketserver.StreamRequestHandler):
    timeout = 10

    def send(self, *lines):
        for line in lines:
            self.wfile.write(line if isinstance(line, bytes) else line.encode() + b"\r\n")

    def handle(self):
        self.send("* OK [CAPABILITY IMAP4REV1 IDLE MOVE] ready")
        while line := self.rfile.readline().decode().strip():
            tag, _, command = line.partition(" ")
            self.server.lines.append(command)
            verb, box = command.split()[0].upper(), self.server.mail
            if verb == "UID":
                verb = command.split()[1].upper()
            if verb == "CAPABILITY":
                self.send("* CAPABILITY IMAP4REV1 IDLE MOVE")
            elif verb == "LIST":
                self.send('* LIST () "/" "INBOX"', '* LIST (\\Junk) "/" "Spam"')
            elif verb in ("SELECT", "EXAMINE"):
                self.send(f"* {len(box)} EXISTS", "* 0 RECENT", "* FLAGS ()",
                          "* OK [UIDVALIDITY 7] ok")
            elif verb == "SEARCH":
                low = int(command.rsplit(" ", 1)[1].split(":")[0]) if ":*" in command else 1
                self.send("* SEARCH " + " ".join(str(u) for u in box if u >= min(low, max(box))))
            elif verb == "FETCH":
                for uid in map(int, command.split()[2].split(",")):
                    raw, item = box[uid], "BODY[]"
                    if "[HEADER]" in command:
                        raw, item = raw.split(b"\r\n\r\n")[0] + b"\r\n\r\n", "BODY[HEADER]"
                    head = f"* {uid} FETCH (UID {uid} FLAGS () " \
                           f'INTERNALDATE "28-Dec-2026 12:00:00 +0000" {item} {{{len(raw)}}}\r\n'
                    self.send(head.encode() + raw + b")\r\n")
            elif verb == "IDLE":
                self.send("+ idling")
                self.server.on_idle()
                self.send(f"* {len(box)} EXISTS")
                self.server.lines.append(self.rfile.readline().decode().strip())
            elif verb == "LOGOUT":
                self.send("* BYE")
            self.send(f"{tag} OK done")


def test_commands_on_the_wire_are_read_only(s, monkeypatch):
    s.acc.mode, s.score = "shadow", 12
    s.acc.junk_retention_days = s.acc.trained_retention_days = 1
    s.acc.junk_poll_interval = s.acc.retention_check_interval = 0
    s.db.conn.execute("DELETE FROM uidvalidity")
    cycles = 0

    def on_idle():
        nonlocal cycles
        cycles += 1
        server.mail[cycles + 1] = mail(cycles + 1)  # new mail wakes the client
        if cycles == 3:
            f.SHUTDOWN.set()

    # The service's own TLS client class, only the encryption is left out.
    # Certificate checks are covered in test_observation.
    monkeypatch.setattr(imapclient.tls, "wrap_socket", lambda sock, context, host: sock)
    monkeypatch.setattr(f.time, "sleep", lambda _: f.SHUTDOWN.set())
    with WireServer() as server:
        s.acc.imap_host, s.acc.imap_port = server.server_address
        server.on_idle = on_idle
        threading.Thread(target=server.serve_forever, daemon=True).start()
        f.SHUTDOWN.clear()
        try:
            f.account_loop(s.acc)
        finally:
            f.SHUTDOWN.clear()
            server.shutdown()

    verbs = [w[1] if w[0] == "UID" else w[0] for w in (x.upper().split() for x in server.lines)]
    assert cycles == 3 and "conn_error" not in obs.events(s), obs.events(s)
    assert set(verbs) - {"CAPABILITY"} == READ_ONLY
    fetches = [x for x in server.lines if "FETCH" in x.upper()]
    assert fetches and all("BODY.PEEK[" in x and "BODY[" not in x for x in fetches)
    assert obs.scored(s) == [12, 12] and obs.learned(s) == []
    assert any(x.upper().startswith("EXAMINE") and "Spam" in x for x in server.lines)
