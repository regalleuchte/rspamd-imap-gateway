# SPDX-License-Identifier: AGPL-3.0-only
"""The evaluation command reads only, stays within its limits and prints no mail content."""

import os

import pytest
import test_imap_baseline as base
import test_observation as obs
import yaml
from imapclient.exceptions import IMAPClientAbortError

import evaluate as cli  # after the helpers, which set STATE_DIR

f, IN, J = base.f, base.IN, base.J
s = base.s

# Appears in every place where mail content or an address could leak from.
SECRET = "zebra"


def message(n=1, extra=""):
    return (
        f"Received: from {SECRET}.example.com ({SECRET} [198.51.100.7]) by mx.example.org with ESMTPS\r\n"
        f"Delivered-To: {SECRET}@example.org\r\nMessage-ID: <m{n}-{SECRET}@example.com>\r\n"
        f"From: {SECRET} <{SECRET}@example.com>\r\nTo: {SECRET}@example.org\r\n{extra}"
        f"Date: Mon, 28 Dec 2026 12:0{n % 10}:00 +0000\r\nSubject: {SECRET} {n}\r\n\r\n{SECRET}\r\n"
    ).encode()


@pytest.fixture
def rspamd(monkeypatch):
    """Scores by the number in the subject. Records what was sent."""
    sent = []

    def check(raw, user):
        sent.append((raw, user))
        n = int(raw.split(b"Subject: " + SECRET.encode())[1].split(b"\r\n")[0])
        return None if n == 99 else (n + 1.0, {"DATE_IN_PAST": 1.0, "URL_PHISH": float(n), "NOTE": 0.0})

    monkeypatch.setattr(cli, "rspamd_check", check)
    return sent


@pytest.fixture
def run(capsys):
    def run(*argv):
        code = cli.main([str(a) for a in argv])
        out, err = capsys.readouterr()
        assert SECRET not in out + err
        return code, out, err

    return run


@pytest.fixture
def account(s, run, tmp_path, monkeypatch):
    monkeypatch.setattr(f, "IMAPClient", lambda *a, **k: s.m)
    monkeypatch.setattr(f, "init_db", lambda: pytest.fail("evaluation must not touch the database"))
    s.m.box[IN].clear()
    s.m.log.clear()
    s.m.writes.clear()

    def call(*argv, mode="shadow", command="account"):
        config = obs.write_config(tmp_path, mode=mode, user=f"{SECRET}@example.org")
        return run(command, "--config", config, "a", *argv)

    return call


def folder(tmp_path, name, *numbers):
    path = tmp_path / name
    path.mkdir()
    for n in numbers:
        (path / f"{SECRET}-{n}.eml").write_bytes(message(n))
    return path


def row(out, first):
    """Cells of the first line that starts with this cell."""
    for line in out.splitlines():
        if line.split()[:1] == [str(first)]:
            return line.split()
    raise AssertionError(f"no line {first!r} in:\n{out}")


# ----- report -------------------------------------------------------------


def test_report_compares_folders_by_threshold(run, rspamd, tmp_path):
    ham, spam = folder(tmp_path, "ham", 0, 1, 2, 3), folder(tmp_path, "spam", 3, 5, 9, 20)
    code, out, _ = run("files", ham, spam)
    assert code == 0
    assert row(out, "ham")[1:5] == ["4", "4", "0", "0"]
    assert row(out, "4")[1:] == ["0", "0.0%", "3", "75.0%"]
    assert row(out, "5")[1:] == ["0", "0.0%", "3", "75.0%"]
    assert row(out, "9")[1:] == ["0", "0.0%", "2", "50.0%"]
    assert row(out, "15")[1:] == ["0", "0.0%", "1", "25.0%"]


def test_age_of_the_mail_does_not_count(run, rspamd, tmp_path):
    code, out, _ = run("files", folder(tmp_path, "spam", 8))
    # The reply says 9 including one point for DATE_IN_PAST.
    assert row(out, "8")[1] == "1" and row(out, "9")[1] == "0"
    assert "leave out the symbol DATE_IN_PAST" in out


def test_float_noise_does_not_hide_a_hit(run, monkeypatch, tmp_path):
    points = 8.1 - 0.1 - 0.0000001
    monkeypatch.setattr(cli, "rspamd_check", lambda raw, user: (points, {}))
    assert row(run("files", folder(tmp_path, "spam", 1))[1], "8")[1] == "1"


def test_symbols_are_listed_with_share_and_mean_points(run, rspamd, tmp_path):
    _, out, _ = run("files", folder(tmp_path, "spam", 2, 4))
    assert row(out, "URL_PHISH")[1:] == ["100.0%", "+3.00"]
    assert "NOTE" not in out.split()  # no points, no influence


def test_refused_blocklist_queries_are_reported(run, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "rspamd_check", lambda raw, user: (1.0, {"URIBL_BLOCKED": 0.0}))
    _, out, _ = run("files", folder(tmp_path, "ham", 1))
    assert "URIBL_BLOCKED" in out and "incomplete" in out


def test_outliers_are_shown_only_on_request(run, rspamd, tmp_path):
    path = folder(tmp_path, "ham", 1, 2, 7)
    assert "12:07" not in run("files", path)[1]
    _, out, _ = run("files", path, "--outliers", 1)
    assert "2026-12-28 12:07" in out and "2026-12-28 12:01" in out and "12:02" not in out


# ----- files --------------------------------------------------------------


def test_files_are_read_without_an_account(run, rspamd, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "load_accounts", lambda path: pytest.fail("no account needed"))
    path = folder(tmp_path, "ham", 1)
    (path / "sub").mkdir()
    (path / "sub" / "B.EML").write_bytes(message(2))
    (path / "._1.eml").write_bytes(b"resource fork")
    (path / "notes.txt").write_bytes(message(3))
    assert run("files", path)[0] == 0
    assert sorted(raw for raw, _ in rspamd) == [message(1), message(2)]
    assert len({user for _, user in rspamd}) == 1


def test_links_and_devices_are_not_followed(run, rspamd, tmp_path):
    outside = folder(tmp_path, "outside", 1)
    path = folder(tmp_path, "ham", 2)
    (path / "link.eml").symlink_to(next(outside.iterdir()))
    (path / "dir").symlink_to(outside)
    os.mkfifo(path / "pipe.eml")
    assert run("files", path)[0] == 0
    assert [raw for raw, _ in rspamd] == [message(2)]


def test_large_and_broken_files_are_counted_not_sent(run, rspamd, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "MAX_FETCH_BYTES", 2000)
    path = folder(tmp_path, "ham", 1)
    (path / "big.eml").write_bytes(message(2) + b"x" * 2000)
    (path / "empty.eml").write_bytes(b"")
    (path / "mbox.eml").write_bytes(b"From someone Mon Dec 28\r\n" + message(3))
    (path / "text.eml").write_bytes(b"just some text\r\n")
    code, out, _ = run("files", path)
    assert code == 1 and len(rspamd) == 1
    assert row(out, "ham")[1:5] == ["5", "1", "1", "3"]


def test_file_sample_is_bounded_and_repeatable(run, rspamd, tmp_path):
    path = folder(tmp_path, "ham", *range(30))
    run("files", path, "--limit", 5)
    first = list(rspamd)
    rspamd.clear()
    run("files", path, "--limit", 5)
    assert rspamd == first and len(first) == 5
    first_names = sorted(path.iterdir())[:5]
    assert [raw for raw, _ in first] != [p.read_bytes() for p in first_names]


@pytest.mark.parametrize("limit", ["0", "-1", "1001", "x"])
def test_limit_has_a_ceiling(limit, tmp_path):
    with pytest.raises(SystemExit):
        cli.main(["files", str(tmp_path), "--limit", limit])


def test_missing_or_empty_folder_is_an_error(run, rspamd, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _, err = run("files", tmp_path / "nowhere", empty)
    assert code == 1 and "nowhere" in err and "empty" in err


# ----- account ------------------------------------------------------------


@pytest.mark.parametrize("mode", ["shadow", "flag", "move"])
def test_account_is_only_read_in_every_mode(s, account, rspamd, mode):
    for n in range(3):
        s.m.put(IN, message(n))
    s.m.put(J, message(9), flags=(b"\\Seen",))
    before = s.m.snapshot()
    code, out, _ = account(IN, J, mode=mode)
    assert code == 0 and row(out, "INBOX")[1:5] == ["3", "3", "0", "0"]
    assert s.m.writes == [] and s.m.snapshot() == before and s.calls == []
    assert {c[0] for c in s.m.log} == {"LOGIN", "LIST", "EXAMINE", "SEARCH", "FETCH", "LOGOUT"}
    assert {user for _, user in rspamd} == {f"{SECRET}@example.org"}


@pytest.mark.parametrize("mode", ["shadow", "flag", "move"])
def test_client_itself_refuses_writes_in_every_mode(s, account, tmp_path, mode):
    acc = f.load_accounts(obs.write_config(tmp_path, mode=mode))[0]
    client = cli.connect(acc)
    with pytest.raises(f.ObservationViolation):
        client.move([1], J)
    with pytest.raises(f.ObservationViolation):
        client.select_folder(IN)


def test_newest_mail_first_one_body_at_a_time(s, account, rspamd, monkeypatch):
    sizes = []
    fetch = s.m.fetch
    monkeypatch.setattr(s.m, "fetch", lambda ids, items: sizes.append((len(ids), items)) or fetch(ids, items))
    for n in range(8):
        s.m.put(IN, message(n))
    _, out, _ = account(IN, "--limit", 3)
    assert [raw for raw, _ in rspamd] == [message(n) for n in (5, 6, 7)]
    assert row(out, "INBOX")[1:3] == ["8", "3"]
    assert {n for n, items in sizes if b"BODY.PEEK[]" in items} == {1}


def test_large_mail_is_not_downloaded(s, account, rspamd, monkeypatch):
    monkeypatch.setattr(cli, "MAX_FETCH_BYTES", 2000)
    s.m.put(IN, message(1))
    big = s.m.put(IN, message(2) + b"x" * 2000)
    _, out, _ = account(IN)
    assert row(out, "INBOX")[1:5] == ["2", "1", "1", "0"]
    assert (IN, big) not in s.m.bodies


def test_unknown_folder_does_not_stop_the_others(s, account, rspamd):
    s.m.put(IN, message(1))
    code, out, err = account("Nope", IN)
    assert code == 1 and "Nope" in err and row(out, "INBOX")[2] == "1"


def test_single_failure_is_counted(s, account, rspamd):
    for n in (1, 99, 2):
        s.m.put(IN, message(n))
    code, out, _ = account(IN)
    assert code == 1 and row(out, "INBOX")[1:5] == ["3", "2", "0", "1"]


def test_rspamd_outage_stops_the_run(s, account, rspamd):
    for _ in range(40):
        s.m.put(IN, message(99))
    code, out, err = account(IN)
    assert code == 3 and "Rspamd" in err and out == "" and len(rspamd) == 5


@pytest.mark.parametrize("step, error", [
    ("login", OSError), ("login", f.IMAPClientError), ("login", ValueError),
    ("select_folder", f.IMAPClientError), ("fetch", OSError), ("fetch", IMAPClientAbortError),
])
def test_errors_do_not_echo_server_text(s, account, rspamd, monkeypatch, error, step):
    def fail(*args, **kwargs):
        raise error(f"LOGIN {SECRET}@example.org password")

    s.m.put(IN, message(1))
    monkeypatch.setattr(s.m, step, fail)
    code, _, err = account(IN)
    assert code != 0 and error.__name__ in err


def test_unknown_account(s, account, rspamd, run, tmp_path):
    config = obs.write_config(tmp_path)
    code, _, err = run("account", "--config", config, "b", IN)
    assert code == 2 and "account" in err and s.m.log == []


def test_broken_config_does_not_print_the_password(tmp_path):
    path = tmp_path / "accounts.yml"
    path.write_text(f'accounts:\n  - name: a\n    password: "{SECRET}\n')
    with pytest.raises(SystemExit) as stop:
        f.load_accounts(path)
    assert SECRET not in str(stop.value) and "line" in str(stop.value)
    assert stop.value.__cause__ is None and stop.value.__suppress_context__
    with pytest.raises(yaml.YAMLError):  # control: the parser itself quotes it
        yaml.safe_load(path.read_text())


# ----- sender address -------------------------------------------------------


@pytest.fixture
def variants(monkeypatch):
    """With a sender every message costs 5 points more."""
    asked = []

    def check(raw, user, url=None, sender=None):
        asked.append(sender)
        return (7.0, {"BASE": 2.0, "RBL_X": 5.0}) if sender else (2.0, {"BASE": 2.0})

    monkeypatch.setattr(cli, "rspamd_check", check)
    return asked


def border(source):
    return f"Received: from {source} by in.mx.example.net (x) with ESMTP id 1; Mon, 28 Dec 2026 12:00:00 +0000\r\n".encode()


def test_files_are_scored_with_and_without_the_sender(variants, run, tmp_path):
    (tmp_path / "ham").mkdir()
    (tmp_path / "ham/1.eml").write_bytes(b"Return-Path: <>\r\n" + border("a.example.org ([198.51.100.7])") + message())
    (tmp_path / "ham/2.eml").write_bytes(border("odd") + message())
    code, out, _ = run("files", "--provider-domain", "mx.example.net", tmp_path / "ham")
    assert code == 0 and len(variants) == 3
    assert row(out, "ham")[1:5] == ["2", "2", "0", "0"] and row(out, "ham+sender")[1:5] == ["2", "2", "0", "0"]
    # The message with an unclear border keeps its score in both variants.
    assert row(out, "5") == ["5", "0", "0.0%", "1", "50.0%"]
    assert "ham: 1 of 2 messages name their sender clearly" in out
    assert row(out, "empty") == ["empty", "envelope", "sender", "50.0%"]


def test_sender_is_not_used_without_the_option(variants, run, tmp_path):
    (tmp_path / "ham").mkdir()
    (tmp_path / "ham/1.eml").write_bytes(border("a.example.org ([198.51.100.7])") + message())
    out = run("files", tmp_path / "ham")[1]
    assert variants == [None] and "sender" not in out


def test_failed_sender_check_counts_as_failure(run, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "rspamd_check", lambda raw, user, url=None, sender=None: None if sender else (1.0, {}))
    (tmp_path / "ham").mkdir()
    (tmp_path / "ham/1.eml").write_bytes(border("a.example.org ([198.51.100.7])") + message())
    code, out, _ = run("files", "--provider-domain", "mx.example.net", tmp_path / "ham")
    assert code == 1 and row(out, "ham")[1:5] == ["1", "0", "0", "1"]
