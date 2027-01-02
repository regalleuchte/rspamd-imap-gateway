# SPDX-License-Identifier: AGPL-3.0-only
"""Behavior of the Rspamd profile and the service's requests with a real Rspamd and Redis.

Start the services first: docker compose -f integration/compose.yml up -d --wait
Run:                      python -m pytest -q integration

Use fresh services for each run. If a test reproduces a defect, name it *_defect
and invert the assertion when fixing it. All mail is synthetic.
"""

import os
import random
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
SCAN, CONTROLLER = "http://127.0.0.1:21333/checkv2", "http://127.0.0.1:21334"
os.environ.setdefault("STATE_DIR", tempfile.mkdtemp(prefix="rig_"))
os.environ["RSPAMD_SCAN_URL"], os.environ["RSPAMD_LEARN_URL"] = SCAN, CONTROLLER
os.environ["RSPAMD_PASSWORD"] = "integration-only"
sys.path.insert(0, str(ROOT / "filter"))
import filter as f  # noqa: E402

SPAM = "loan winner bonus payout casino discount click exclusive bitcoin yield guaranteed parcel verify locked urgent".split()
HAM = "minutes meeting thursday attached invoice family garden holiday school club appointment heating birthday photos bicycle".split()
COMMON = "the and with for your please today we you is a on from to in not also still or when then".split()


@pytest.fixture(scope="session", autouse=True)
def services():
    try:
        requests.get("http://127.0.0.1:21333/ping", timeout=3).raise_for_status()
    except requests.RequestException:
        pytest.skip("integration services are not running, see the module docstring")


def address():
    return f"u{uuid.uuid4().hex[:12]}@example.org"


def mail(words, to, extra="", rng=random):
    body = " ".join(rng.choice(words if rng.random() < 0.5 else COMMON) for _ in range(70))
    return (
        f"{extra}From: sender@example.com\r\nTo: {to}\r\nSubject: {rng.choice(words)} {rng.choice(words)}\r\n"
        f"Message-ID: <{uuid.uuid4().hex}@example.com>\r\nDate: Mon, 28 Dec 2026 12:00:00 +0100\r\n"
        f"MIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n{body}\r\n"
    ).encode()


def suspicious(n, to):
    """Scores between the greylist and reject actions without any training."""
    return (
        f'From: "service@bank.example" <a{n}@mail{n}.example.com>\r\nTo: {to}\r\nSubject: Refund {n} $$$\r\n'
        f"Message-ID: <{uuid.uuid4().hex}@example.com>\r\nMIME-Version: 1.0\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        f"Click http://192.0.2.{n + 1}/login.php?x={n} message number {n}\r\n"
    ).encode()


def symbols(raw, user, **headers):
    # A unique envelope sender keeps greylisting out of the Bayes checks.
    response = requests.post(
        SCAN, data=raw, headers={"Rcpt": user, "From": address(), **headers}, timeout=30
    )
    response.raise_for_status()
    return response.json()["symbols"]


def compose(*args):
    """Output of a docker compose command for the integration services."""
    done = subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "integration/compose.yml"), *args],
        capture_output=True, text=True,
    )
    return done.stdout + done.stderr


def service_symbols(raw, identity):
    """Symbols of the reply to the request that the service itself sends."""
    replies, post = [], requests.post

    def record(*args, **kwargs):
        replies.append(post(*args, **kwargs))
        return replies[-1]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(f.requests, "post", record)
        assert f.rspamd_scan(raw, 100, user=identity) is not None
    return replies[0].json()["symbols"]


def redis(*args):
    return compose("exec", "-T", "redis", "redis-cli", "--raw", *args).split()


def tokens(user):
    """(number of learned tokens, number of those with an expiry date)"""
    script = """local n, e = 0, 0
        for _, key in ipairs(redis.call('KEYS', ARGV[1])) do
            n = n + 1
            if redis.call('TTL', key) ~= -1 then e = e + 1 end
        end
        return {n, e}"""
    return tuple(int(n) for n in redis("EVAL", script, "0", f"RS{user}_*"))


@pytest.fixture(scope="session")
def trained():
    user, rng = address(), random.Random(1)
    outcomes = {"spam": 0, "ham": 0}
    for _ in range(230):
        for kind, words in (("spam", SPAM), ("ham", HAM)):
            raw = mail(words, user, rng=rng)
            outcomes[kind] += f.rspamd_learn(raw, kind, user, policy=f.ACTIVE) == "learned"
    assert min(outcomes.values()) >= 200, outcomes
    return user, tokens(user)[0]


def test_every_suspicious_mail_gets_its_own_score():
    user = address()
    scores = [f.rspamd_scan(suspicious(n, user), 100, user=user) for n in range(4)]
    assert min(scores) >= 4, scores


def test_same_mail_scores_without_shared_envelope():
    """Control: the mail scores without the envelope the service sends."""
    user = address()
    for n in range(4):
        found = symbols(suspicious(n, user), user)
        assert sum(s["score"] for s in found.values()) >= 4


def test_configured_identity_beats_headers_in_the_message(trained):
    user, _ = trained
    other = address()
    assert "BAYES_HAM" in service_symbols(mail(HAM, user), user)
    for to, extra in (
        (user, ""),
        (user, f"Delivered-To: {other}\r\n"),
        (other, f"Delivered-To: {user}\r\nDelivered-To: {other}\r\n"),  # forwarded
        (other, ""),  # alias or mailing list
    ):
        raw = mail(SPAM, to, extra=extra)
        assert "BAYES_SPAM" in service_symbols(raw, user), (to, extra)
        # Nor can a message choose the model of another account.
        assert "BAYES_SPAM" not in service_symbols(raw, address()), (to, extra)


def test_training_ignores_headers_in_the_message():
    user, other = address(), address()
    raw = mail(SPAM, other, extra=f"Delivered-To: {other}\r\n")
    assert f.rspamd_learn(raw, "spam", user, policy=f.ACTIVE) == "learned"
    assert tokens(user)[0] > 0 and tokens(other) == (0, 0)


def test_accounts_are_isolated_and_sharing_is_explicit():
    raw, first, second, pool = mail(SPAM, address()), address(), address(), f"pool-{uuid.uuid4().hex[:8]}"
    assert f.rspamd_learn(raw, "spam", first, policy=f.ACTIVE) == "learned"
    before = tokens(first)
    assert tokens(second) == (0, 0)
    assert f.rspamd_learn(raw, "ham", second, policy=f.ACTIVE) == "learned"
    assert tokens(first) == before
    # Two accounts with the same bayes_user reach the same model.
    assert f.rspamd_learn(raw, "spam", pool, policy=f.ACTIVE) == "learned"
    assert f.rspamd_learn(raw, "spam", pool.upper(), policy=f.ACTIVE) == "already"


def test_earlier_training_stays_readable():
    """Before M2 the identity was prepended to the message as Delivered-To."""
    user = address()
    raw = mail(SPAM, user)
    old = requests.post(
        f"{CONTROLLER}/learnspam", data=f"Delivered-To: {user}\r\n".encode() + raw,
        headers={"Password": "integration-only"}, timeout=30,
    )
    assert old.status_code == 200
    before = tokens(user)
    assert before[0] > 0
    assert f.rspamd_learn(raw, "spam", user, policy=f.ACTIVE) == "already"
    assert tokens(user) == before


def test_deliver_to_request_header_selects_identity(trained):
    """Control: this is the Rspamd feature that the service relies on."""
    user, _ = trained
    alias = mail(SPAM, user, extra=f"Delivered-To: {address()}\r\n")
    assert "BAYES_SPAM" in symbols(alias, user, **{"Deliver-To": user})
    assert "BAYES_SPAM" not in symbols(alias, user, **{"Deliver-To": address()})


@pytest.mark.parametrize("headers", [
    "To: m\u20acier@example.org\r\n", "To: \r\n", "To: undisclosed-recipients:;\r\n",
    "To: <<>>, @, \x01\r\n", "", "Delivered-To: \r\nDelivered-To: \u20ac\r\n",
])
def test_no_message_header_prevents_scoring(headers):
    raw = f"{headers}Message-ID: <x@example.com>\r\n\r\nHi\r\n".encode()
    assert service_symbols(raw, "u@example.org")


@pytest.mark.parametrize("identity", ["u@example.org", "user01", "family pool", "\u20ac"])
def test_login_name_does_not_change_the_score(identity):
    found = service_symbols(mail(HAM, "u@example.org"), identity)
    assert not {"BROKEN_HEADERS", "FORGED_RECIPIENTS"} & set(found)


def test_alias_and_list_mail_is_not_called_forged():
    found = service_symbols(mail(HAM, "list@lists.example.net"), "u@example.org")
    assert not {"FORGED_RECIPIENTS", "FORGED_SENDER", "FROM_NEQ_ENVFROM"} & set(found)


# Real hop from the sender, then a hop inside the provider without a host name.
SENDER_HOP = (
    "Received: from mail.example.com (mail.example.com [198.51.100.7])\r\n"
    "\tby mx.example.org (Postfix) with ESMTPS id A1; Mon, 28 Dec 2026 12:00:01 +0100\r\n"
)
INNER_HOP = (
    "Received: from unknown (unknown [203.0.113.9])\r\n"
    "\tby store.example.org (Postfix) with ESMTP id B2; Mon, 28 Dec 2026 12:00:02 +0100\r\n"
)


@pytest.mark.parametrize("hops", ["", SENDER_HOP, INNER_HOP + SENDER_HOP])
def test_received_headers_do_not_stand_in_for_the_client(hops):
    """Which hop is the sender's depends on the provider and is unknown until M3."""
    found = service_symbols(mail(HAM, "u@example.org", extra=hops), "u@example.org")
    client_checks = ("R_SPF", "RDNS_", "HFILTER_HELO", "HFILTER_HOSTNAME", "ASN", "AUTH_NA", "VIOLATED_DIRECT")
    assert not [name for name in found if name.startswith(client_checks)]


@pytest.mark.parametrize("header", ["File", "Path"])
def test_scan_requests_cannot_read_files_of_rspamd(header):
    response = requests.post(SCAN, data=mail(HAM, address()), headers={header: "/etc/passwd"}, timeout=30)
    assert response.status_code == 400 and "not allowed" in response.json()["error"]


def test_dmarc_failure_without_spf_costs_nothing():
    """DMARC passes with SPF or DKIM. SPF cannot be checked, so a failure proves nothing."""
    raw = mail(HAM, "u@example.org").replace(b"From: sender@example.com", b"From: news@strict.example")
    found = service_symbols(raw, "u@example.org")
    assert found["DMARC_POLICY_REJECT"]["score"] == found["BLACKLIST_DMARC"]["score"] == 0


def test_dmarc_success_by_signature_still_counts():
    raw = (ROOT / "integration/signed.eml").read_bytes()
    found = service_symbols(raw, "u@example.org")
    assert found["R_DKIM_ALLOW"]["score"] < 0 and found["DMARC_POLICY_ALLOW"]["score"] < 0
    changed = service_symbols(raw.replace(b"minutes", b"payment"), "u@example.org")
    assert changed["R_DKIM_REJECT"]["score"] > 0 and "DMARC_POLICY_ALLOW" not in changed


@pytest.mark.parametrize(("ip", "spf", "listed"), [
    ("198.51.100.7", "R_SPF_ALLOW", False), ("198.51.100.8", "R_SPF_ALLOW", True), ("198.51.100.9", "R_SPF_FAIL", False),
])
def test_sender_address_enables_spf_and_blocklists(ip, spf, listed):
    raw = mail(HAM, "u@example.org")
    sender = f.Sender(ip, "mail.signed.example", "<bounce@signed.example>")
    found = f.rspamd_check(raw, "u@example.org", sender=sender)[1]
    assert spf in found and ("RBL_SPAMHAUS_XBL" in found) == listed
    assert not {"R_SPF_ALLOW", "R_SPF_FAIL", "RBL_SPAMHAUS_XBL"} & set(f.rspamd_check(raw, "u@example.org")[1])


def test_read_receipt_request_costs_nothing():
    raw = mail(HAM, "u@example.org", extra="Disposition-Notification-To: sender@example.com\r\n")
    assert service_symbols(raw, "u@example.org")["HEADER_FORGED_MDN"]["score"] == 0


def test_scoring_does_not_train_the_neural_module(trained):
    user, _ = trained
    for n in range(10):
        raw = suspicious(n, user).replace(b"message number", b" ".join(w.encode() for w in SPAM))
        assert f.rspamd_scan(raw, 100, user=user) >= 8
    time.sleep(1)  # vectors are stored after the reply
    assert redis("KEYS", "rn*") == []


def test_fuzzy_lookup_uses_a_valid_key():
    assert "bad encryption key" not in compose("exec", "-T", "rspamd", "rspamadm", "configtest")
    rules = compose("exec", "-T", "rspamd", "rspamadm", "configdump", "fuzzy_check")
    assert rules.count("encryption_key") == 1 and "read_only = true" in rules


def test_no_blocklist_rule_without_weight():
    config = compose("exec", "-T", "rspamd", "rspamadm", "configdump", "rbl")
    assert "SPAMHAUS_SBL" in config  # the image's own weighted rules
    assert not [name for name in ("RBL_SPAMHAUS_ZEN", "RBL_ABUSIX", "RBL_SPAMCOP") if name in config]


def test_learned_tokens_survive_cleanup(trained):
    user, before = trained

    def cycles():
        return compose("logs", "rspamd").count("finished expiry cycle")

    # The first cycle to end may have started before the training did.
    target, deadline = cycles() + 2, time.time() + 90
    while cycles() < target:
        assert time.time() < deadline, "token cleanup did not run"
        time.sleep(1)
    assert before > 0 and tokens(user) == (before, 0)


def test_learning_into_full_redis_is_reported_as_error():
    """Redis refuses new data at maxmemory. That must not look like success."""
    user = address()
    assert f.rspamd_learn(mail(SPAM, user), "spam", user, policy=f.ACTIVE) == "learned"
    stored = tokens(user)
    redis("CONFIG", "SET", "maxmemory", "1mb")
    try:
        assert f.rspamd_learn(mail(HAM, user), "ham", user, policy=f.ACTIVE) == "error"
    finally:
        redis("CONFIG", "SET", "maxmemory", "0")
    assert tokens(user) == stored
    assert f.rspamd_learn(mail(HAM, user), "ham", user, policy=f.ACTIVE) == "learned"
