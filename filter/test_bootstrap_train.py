# SPDX-License-Identifier: AGPL-3.0-only
"""The training CLI must respect observation mode."""

import sys

import pytest
import test_imap_baseline as base
import test_observation as obs

import bootstrap_train as cli  # after the helpers, which set STATE_DIR

f, RAW = base.f, base.RAW
s = base.s
SRC, DONE = "Bootstrap-Spam", "Bootstrap-Done"


@pytest.fixture
def train(s, tmp_path, monkeypatch):
    s.m.box[SRC], s.m.box[DONE] = {}, {}
    s.m.put(SRC)
    s.m.log.clear()
    s.m.writes.clear()
    s.connections = 0

    def connect(*args, **kwargs):
        s.connections += 1
        return s.m

    monkeypatch.setattr(f, "IMAPClient", connect)
    monkeypatch.setattr(cli, "RSPAMD_PASSWORD", "synthetic")

    def run(mode, *extra):
        config = obs.write_config(tmp_path, mode=mode)
        argv = ["bootstrap_train.py", "a", SRC, "spam", "--config", str(config), *extra]
        monkeypatch.setattr(sys, "argv", argv)
        return cli.main()

    return run


@pytest.mark.parametrize("extra", [(), ("--move-to", DONE)])
def test_shadow_account_is_refused_before_connecting(s, train, capsys, extra):
    assert train("shadow", *extra) == 2
    assert s.connections == 0 and s.m.log == [] and s.calls == []
    assert "--dry-run" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["shadow", "move"])
def test_dry_run_only_reads(s, train, mode):
    before = s.m.snapshot()
    assert train(mode, "--dry-run", "--move-to", DONE) == 0
    assert ("EXAMINE", SRC) in s.m.log
    assert s.m.writes == [] and s.m.snapshot() == before and s.calls == []


def test_active_account_trains_and_moves(s, train):
    assert train("move", "--move-to", DONE) == 0
    assert [c[0] for c in s.calls] == ["learnspam"] and s.m.moves == [(SRC, DONE)]
