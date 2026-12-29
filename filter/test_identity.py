# SPDX-License-Identifier: AGPL-3.0-only
"""One Bayes identity per account, the same for scoring and training."""

import pytest
import test_imap_baseline as base
import yaml

f, IN, RAW = base.f, base.IN, base.RAW
s = base.s  # the shared fixture


def test_scan_request_contains_no_invented_envelope(s):
    s.m.put(IN)
    s.run(f.scan_inbox)
    assert set(s.calls[0][2]) == {"Deliver-To"}


def load(tmp_path, *accounts, **defaults):
    fixed = {"password": "x", "imap_host": "imap.example.org"}
    entries = [{"name": f"a{n}", **fixed, **acc} for n, acc in enumerate(accounts)]
    path = tmp_path / "accounts.yml"
    path.write_text(yaml.safe_dump({"defaults": defaults, "accounts": entries}, allow_unicode=True))
    return f.load_accounts(path)


def test_identity_is_the_login_unless_configured(tmp_path):
    plain, pooled = load(tmp_path, {"user": "u@example.org"}, {"user": "v", "bayes_user": "pool"})
    assert (plain.identity, pooled.identity) == ("u@example.org", "pool")


@pytest.mark.parametrize("identity", ["u@example.org", "user01", "family pool", "j\u00fcrgen", "\u20ac"])
def test_scan_and_learn_send_the_same_identity_and_the_original_message(s, identity):
    s.acc.bayes_user = identity
    s.m.put(IN)
    s.run(f.scan_inbox)
    s.m.put(s.acc.ham_train)
    s.run(f.drain_train_ham)
    scan, learn = s.calls
    assert (scan[0], learn[0]) == ("checkv2", "learnham")
    assert scan[2]["Deliver-To"] == learn[2]["Deliver-To"] == identity.encode()
    assert scan[1] == learn[1] == RAW


@pytest.mark.parametrize("identity", [" u@example.org", "u@example.org ", "<u@example.org>", "a\tb", "a\r\nb", " "])
@pytest.mark.parametrize("key", ["user", "bayes_user"])
def test_ambiguous_identity_is_rejected(tmp_path, key, identity):
    with pytest.raises(SystemExit, match="a0"):
        load(tmp_path, {"user": "u@example.org", key: identity})


@pytest.mark.parametrize("second", [
    {"user": "info", "imap_host": "imap.example.net"},
    {"user": "INFO", "imap_host": "imap.example.net"},  # Rspamd ignores case
    {"user": "other", "bayes_user": "info"},
])
def test_accounts_never_share_a_model_by_accident(tmp_path, second):
    with pytest.raises(SystemExit, match="a0.*a1.*bayes_user"):
        load(tmp_path, {"user": "info"}, second)


def test_sharing_works_when_every_account_asks_for_it(tmp_path):
    each = load(tmp_path, {"user": "info", "bayes_user": "pool"}, {"user": "info", "bayes_user": "pool"})
    default = load(tmp_path, {"user": "u"}, {"user": "v"}, bayes_user="pool")
    assert {a.identity for a in [*each, *default]} == {"pool"}
