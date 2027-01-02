# SPDX-License-Identifier: AGPL-3.0-only
"""The sender's address comes from the provider's own header line and nowhere else."""

from types import SimpleNamespace

import pytest
import test_learn as helpers
import yaml

f = helpers.f
PROVIDER = ("mx.example.net",)
FORGED = "Received: from good.example ([192.0.2.1]) by in.mx.example.net (x) with ESMTPS id 1; Mon, 1 Jan 2027 00:00:00 +0000"


def raw(*lines):
    return ("\r\n".join([*lines, "From: a@example.org", "Subject: x"]) + "\r\n\r\nReceived: from body").encode()


def line(source, by="in.mx.example.net"):
    return f"Received: from {source}\r\n\tby {by} (x 1.2 OK)\r\n\twith ESMTPS id 2; Mon, 1 Jan 2027 00:00:00 +0000"


@pytest.mark.parametrize(("source", "ip", "helo"), [
    ("mail.example.org ([198.51.100.7])", "198.51.100.7", "mail.example.org"),
    ("mail.example.org (ptr.example.org [198.51.100.7])", "198.51.100.7", "mail.example.org"),
    ("mail.example.org (ptr.example.org [IPv6:2001:db8::7])", "2001:db8::7", "mail.example.org"),
    ("mail.example.org ([2001:db8::7])", "2001:db8::7", "mail.example.org"),
    # The sender chooses the name, but not the address in the brackets.
    ("[192.0.2.1] (ptr.example.org [198.51.100.7])", "198.51.100.7", "[192.0.2.1]"),
])
def test_address_and_name_from_the_border(source, ip, helo):
    found = f.sender_of(raw("Return-Path: <bounce@example.org>", line(source), FORGED), PROVIDER)
    assert found == f.Sender(ip, helo, "<bounce@example.org>")


def test_internal_hops_with_private_addresses_are_skipped():
    found = f.sender_of(raw(line("a.mx.example.net ([10.0.0.4])"), line("mail.example.org ([198.51.100.7])"), FORGED), PROVIDER)
    assert found.ip == "198.51.100.7"


@pytest.mark.parametrize("top", [
    line("mail.example.org ([198.51.100.7])", by="mx.example.com"),  # not written by the provider
    line("mail.example.org ([198.51.100.7])", by="evil-mx.example.net"),
    line("own.mx.example.net ([198.51.100.7])"),  # claims to be the provider
    line("mail.example.org ([192.0.2.1]) ([198.51.100.7])"),
    line("[192.0.2.1] (helo=mail.example.org)"),
    line("mail.example.org (helo [192.0.2.1] [198.51.100.7])"),
    line("mail.example.org ([999.1.1.1])"),
    "Received: by in.mx.example.net (x) id 3; Mon, 1 Jan 2027 00:00:00 +0000",
    "Received: nonsense",
])
def test_unclear_border_never_falls_through_to_a_forged_line(top):
    assert f.sender_of(raw(top, FORGED), PROVIDER) is None


def test_off_without_provider_domains():
    assert f.sender_of(raw(line("mail.example.org ([198.51.100.7])")), ()) is None


@pytest.mark.parametrize(("lines", "envelope"), [
    (["Return-Path: <>"], "<>"),
    ([], None),
    (["Return-Path: <>", "Return-Path: <forged@example.net>"], "<>"),  # the provider writes on top
    (["Return-Path: odd value"], None),
    (["Return-Path: <b\u00fc@example.org>"], None),
])
def test_envelope_sender(lines, envelope):
    assert f.sender_of(raw(*lines, line("mail.example.org ([198.51.100.7])")), PROVIDER).envelope == envelope


def test_envelope_sender_below_the_border_is_forged():
    found = f.sender_of(raw(line("mail.example.org ([198.51.100.7])"), "Return-Path: <boss@example.net>"), PROVIDER)
    assert found.envelope is None


@pytest.mark.parametrize("sender", [
    f.Sender("198.51.100.7", "mail.example.org", "<b@example.org>"), f.Sender("198.51.100.7", None, None), None,
])
def test_request_carries_the_sender_only_if_given(monkeypatch, sender):
    sent = []

    def post(url, data, headers, **kwargs):
        sent.append(headers)
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"score": 1, "symbols": {}})

    monkeypatch.setattr(f.requests, "post", post)
    f.rspamd_check(b"", "u", sender=sender)
    extra = {k: v for k, v in sent[0].items() if k != "Deliver-To"}
    expected = {} if sender is None else {
        k: v for k, v in (("IP", sender.ip), ("Helo", sender.helo), ("From", sender.envelope)) if v}
    assert extra == expected


@pytest.mark.parametrize(("value", "expected"), [
    (None, ()), ([], ()), ("mx.example.net", ("mx.example.net",)), (["MX.example.net", "b.example"], ("mx.example.net", "b.example")),
])
def test_setting(tmp_path, value, expected):
    path = tmp_path / "a.yml"
    entry = {"name": "a", "user": "u@example.org", "password": "synthetic", "imap_host": "imap.invalid"}
    path.write_text(yaml.safe_dump({"accounts": [{**entry, "provider_domains": value}]}))
    assert f.load_accounts(path)[0].provider_domains == expected


@pytest.mark.parametrize("value", ["de", ["a b.example"], [3], {"a": 1}, [""]])
def test_odd_setting_is_refused(tmp_path, value):
    path = tmp_path / "a.yml"
    entry = {"name": "a", "user": "u@example.org", "password": "synthetic", "imap_host": "imap.invalid"}
    path.write_text(yaml.safe_dump({"accounts": [{**entry, "provider_domains": value}]}))
    with pytest.raises(SystemExit, match="provider_domains"):
        f.load_accounts(path)
