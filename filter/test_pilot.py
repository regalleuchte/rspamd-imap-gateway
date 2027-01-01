# SPDX-License-Identifier: AGPL-3.0-only
"""Settings for the observation pilot in compose.yml."""

import pytest
import test_imap_baseline as base
import test_observation as obs

f = base.f


@pytest.mark.parametrize("mode", ["flag", "move"])
@pytest.mark.parametrize("value", ["1", "true", "no"])  # any text, so a typo does not open it
def test_observe_only_rejects_active_accounts(tmp_path, monkeypatch, mode, value):
    config = obs.write_config(tmp_path, mode=mode)
    assert f.load_accounts(config)[0].mode == mode
    monkeypatch.setenv("OBSERVE_ONLY", value)
    with pytest.raises(SystemExit, match="a: .*shadow"):
        f.load_accounts(config)
    assert f.load_accounts(obs.write_config(tmp_path, mode="shadow"))[0].policy == f.OBSERVE


@pytest.fixture
def main(tmp_path, monkeypatch):
    """Start the service with one account whose thread only records the start."""
    started = []
    monkeypatch.setattr(f, "STATE_DIR", tmp_path)
    monkeypatch.setattr(f, "DB_PATH", tmp_path / "spamfilter.db")
    monkeypatch.setattr(f, "HEARTBEAT_PATH", tmp_path / "heartbeat")
    monkeypatch.setattr(f, "install_signal_handlers", lambda: None)
    monkeypatch.setattr(f, "account_loop", lambda acc: started.append(acc.mode) or f.SHUTDOWN.set())

    def run(mode, password):
        started.clear()
        monkeypatch.setattr(f, "CONFIG_PATH", obs.write_config(tmp_path, mode=mode))
        monkeypatch.setattr(f, "RSPAMD_PASSWORD", password)
        f.SHUTDOWN.clear()
        try:
            return f.main(), started
        finally:
            f.SHUTDOWN.clear()

    return run


def test_observation_needs_no_controller_password(main):
    assert main("shadow", "") == (0, ["shadow"])


@pytest.mark.parametrize("mode", ["flag", "move"])
def test_active_modes_still_need_it(main, mode):
    assert main(mode, "") == (2, [])
    assert main(mode, "synthetic") == (0, [mode])
