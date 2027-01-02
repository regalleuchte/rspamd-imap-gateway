# SPDX-License-Identifier: AGPL-3.0-only
"""The inventory shows how a provider works without showing mail or addresses."""

import threading

import imapclient
import pytest
import test_evaluate as ev
import test_imap_baseline as base
import test_observation as obs
import test_observation_end_to_end as wire

f, IN, J, SECRET = base.f, base.IN, base.J, ev.SECRET
s, run, account, rspamd = base.s, ev.run, ev.account, ev.rspamd


def hop(source, by, extra="with ESMTPS (TLS1.3)"):
    return (
        f"Received: from {source}\r\n\tby {by} {extra}\r\n"
        f"\tid {SECRET}7 for <{SECRET}@example.org>; Mon, 28 Dec 2026 12:00:00 +0000\r\n"
    )


OUTSIDE = f"{SECRET}.example.com ({SECRET}.example.com [198.51.100.7])"
INNER = hop("mx.example.org ([10.0.0.3])", "store.example.org", "with LMTP")
BORDER = hop(OUTSIDE, "mx.example.org (Mail 1.0)")
BELOW = hop(f"laptop.{SECRET}.example ([192.168.1.9])", f"{SECRET}.example.com")


def mail(*hops, extra=""):
    return ("".join(hops) + f"{extra}From: {SECRET}@example.com\r\nSubject: {SECRET}\r\n\r\n{SECRET}").encode()


@pytest.fixture
def inspect(account):
    return lambda *argv, **kw: account(*argv, command="inspect", **kw)


@pytest.mark.parametrize("mode", ["shadow", "move"])
def test_inventory_is_read_only(s, inspect, mode):
    s.m.put(IN, mail(BORDER), flags=(b"\\Seen",))
    before = s.m.snapshot()
    code, out, _ = inspect(mode=mode)
    assert code == 0 and s.m.writes == [] and s.m.snapshot() == before and s.calls == []
    assert {c[0] for c in s.m.log} <= {"LOGIN", "LIST", "EXAMINE", "SEARCH", "FETCH", "LOGOUT"}
    assert not s.m.bodies
    assert "IMAP4REV1" in out and "delimiter: /" in out and "100" in ev.row(out, "INBOX")


def test_only_well_known_folders_are_named(s, inspect):
    s.m.box = {IN: {}, "Mist": {}, f"{SECRET} family": {}, "Parent": {}}
    flags = {"Mist": (b"\\Junk", b"\\HasNoChildren"), "Parent": (b"\\Noselect",)}
    s.m.list_folders = lambda: [(flags.get(name, ()), b"/", name) for name in s.m.box]
    _, out, _ = inspect()
    assert ev.row(out, "Mist") and "\\Junk" in out and "Parent" not in out
    assert ev.row(out, "folder-3") and ("EXAMINE", "Parent") not in s.m.log
    s.m.box["Plain"] = {}
    del s.m.box[f"{SECRET} family"]
    assert "Plain" not in inspect()[1] and "Plain" in inspect("--show-names")[1]


def fingerprint(out):
    return ev.row(out, "INBOX")[-1]


def test_fingerprint_changes_with_flags_and_messages(s, inspect):
    uid = s.m.put(IN, mail(BORDER))
    first = fingerprint(inspect()[1])
    assert fingerprint(inspect()[1]) == first
    s.m.box[IN][uid] = (mail(BORDER), (b"\\Recent",), None)
    assert fingerprint(inspect()[1]) == first  # set by the server for each session
    s.m.box[IN][uid] = (mail(BORDER), (b"\\Seen",), None)
    seen = fingerprint(inspect()[1])
    s.m.put(IN, mail(BORDER), flags=(b"\\Seen",))
    assert len({first, seen, fingerprint(inspect()[1])}) == 3


def test_received_chain_ends_at_the_provider_border(s, inspect):
    for _ in range(3):
        s.m.put(IN, mail(INNER, BORDER, BELOW))
    s.m.put(IN, mail(BORDER))
    _, out, _ = inspect("--provider-domain", "example.org")
    assert "3 of 4 messages" in out and "1 of 4 messages" in out
    assert "1  from mx.example.org [private] by store.example.org with LMTP" in out
    assert "2  from other host [public] by mx.example.org with ESMTPS  <- sender" in out
    assert "example.com" not in out and "198.51.100" not in out and "10.0.0" not in out


def test_provider_domain_must_match_whole_labels(s, inspect):
    s.m.put(IN, mail(hop(f"{SECRET}.notexample.org ([198.51.100.7])", "notexample.org")))
    _, out, _ = inspect("--provider-domain", "example.org")
    assert "notexample" not in out and "no border found" in out


def test_without_provider_domain_no_host_is_named(s, inspect):
    s.m.put(IN, mail(INNER, BORDER))
    _, out, _ = inspect()
    assert "example." not in out and "no border found" in out


@pytest.mark.parametrize("header", [
    "Received: \r\n", "Received: by\r\n", f"Received: from [{SECRET}] by ; x\r\n",
    f"Received: (qmail {SECRET} invoked by uid 1)\r\n", f"Received: from a ([999.1.1.1]) by {SECRET} with {SECRET}\r\n",
    "",
])
def test_odd_received_headers_are_survived(s, inspect, header):
    s.m.put(IN, mail(header))
    assert inspect("--provider-domain", "example.org")[0] == 0


def test_delivery_headers_are_compared_with_the_login(s, inspect):
    for address in (f"{SECRET}@example.org", f"<{SECRET.upper()}@example.org>", "alias@example.org", "x@example.net"):
        s.m.put(IN, mail(extra=f"Delivered-To: {address}\r\n"))
    s.m.put(IN, mail(extra=f"X-Prov-Check: {SECRET}\r\nReturn-Path: <{SECRET}@example.com>\r\n"))
    _, out, _ = inspect("--header-prefix", "X-Prov")
    assert "Delivered-To: login 2, same domain 1, other domain 1, missing 1" in out
    assert ev.row(out, "X-Prov-Check")[1:] == ["1"] and ev.row(out, "Return-Path")[1:] == ["1"]
    assert "x-prov-check" not in inspect()[1].lower()


def test_sample_reads_headers_of_the_newest_mail(s, inspect, monkeypatch):
    asked, fetch = [], s.m.fetch
    monkeypatch.setattr(s.m, "fetch", lambda ids, items: asked.append((list(ids), items)) or fetch(ids, items))
    uids = [s.m.put(IN, mail(BORDER)) for _ in range(5)]
    inspect("--sample", 2)
    assert (uids[-2:], [b"BODY.PEEK[HEADER]"]) in asked


@pytest.mark.parametrize("argv", [["account", "a", IN], ["inspect", "a"]])
def test_commands_on_the_wire_are_read_only(s, rspamd, run, monkeypatch, tmp_path, argv):
    monkeypatch.setattr(imapclient.tls, "wrap_socket", lambda sock, context, host: sock)
    with wire.WireServer() as server:
        server.mail = {n: ev.message(n) for n in (1, 2)}
        host, port = server.server_address
        config = obs.write_config(tmp_path, mode="move", imap_host=host, imap_port=port)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            code, out, _ = run(*argv, "--config", config)
        finally:
            server.shutdown()
    words = [line.upper().split() for line in server.lines]
    verbs = {w[1] if w[0] == "UID" else w[0] for w in words}
    assert code == 0 and "INBOX" in out
    assert verbs - {"CAPABILITY"} == {"LOGIN", "LIST", "EXAMINE", "SEARCH", "FETCH", "LOGOUT"}
    assert all("BODY[" not in line.upper() for line in server.lines)
