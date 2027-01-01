# SPDX-License-Identifier: AGPL-3.0-only
"""The scan request shared by the service and the evaluation command."""

from types import SimpleNamespace

import pytest
import test_learn as helpers

f = helpers.f
REPLY = {
    "score": 4.5,
    "symbols": {
        "R_DKIM_REJECT": {"score": 1, "options": ["example.org:s=x"]},
        "DATE_IN_PAST": {"score": 1.0},
    },
}


@pytest.fixture
def rspamd(monkeypatch):
    state = SimpleNamespace(reply=REPLY, requests=[], error=None)

    def post(url, data, headers, **kwargs):
        state.requests.append((url, data, headers))
        if state.error:
            raise state.error
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: state.reply)

    monkeypatch.setattr(f.requests, "post", post)
    return state


def test_result_has_score_and_symbol_weights_but_no_details(rspamd):
    score, symbols = f.rspamd_check(b"raw", "u@example.org")
    assert score == 4.5 and symbols == {"R_DKIM_REJECT": 1.0, "DATE_IN_PAST": 1.0}


def test_service_and_evaluation_send_the_same_request(rspamd):
    f.rspamd_check(b"raw", "u@example.org")
    assert f.rspamd_scan(b"raw", 100, user="u@example.org") == 4.5
    assert rspamd.requests[0] == rspamd.requests[1]


def test_service_still_discards_implausible_scores(rspamd):
    assert f.rspamd_scan(b"raw", 4, user="u") is None
    assert f.rspamd_check(b"raw", "u")[0] == 4.5


@pytest.mark.parametrize("reply", [
    {}, [], None, {"score": "9"}, {"score": True}, {"score": float("nan")},
])
def test_unusable_reply_is_no_result(rspamd, reply):
    rspamd.reply = reply
    assert f.rspamd_check(b"raw", "u") is None and f.rspamd_scan(b"raw", 100, user="u") is None


def test_missing_or_odd_symbols_do_not_hide_the_score(rspamd):
    for symbols in (None, [], {"A": None, "B": {"score": "x"}, "C": {"score": 2}}):
        rspamd.reply = {"score": 1, "symbols": symbols}
        score, found = f.rspamd_check(b"raw", "u")
        assert score == 1 and found in ({}, {"C": 2.0})


def test_connection_error_is_no_result(rspamd):
    rspamd.error = f.requests.ConnectionError("down")
    assert f.rspamd_check(b"raw", "u") is None
