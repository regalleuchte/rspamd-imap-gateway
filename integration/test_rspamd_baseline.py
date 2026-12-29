# SPDX-License-Identifier: AGPL-3.0-only
"""Observed behavior of the inherited Rspamd profile with a real Rspamd and Redis.

Start the services first: docker compose -f integration/compose.yml up -d --wait
Run:                      python -m pytest -q integration

Like filter/test_imap_baseline.py, tests named *_defect pass while the defect
exists. Invert the assertion when fixing it. All mail is synthetic.
"""

import os
import random
import socket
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


def redis_keys():
    with socket.create_connection(("127.0.0.1", 26379), 5) as conn:
        conn.sendall(b"DBSIZE\r\n")
        return int(conn.recv(64).strip().lstrip(b":"))


@pytest.fixture(scope="session")
def trained():
    user, rng = address(), random.Random(1)
    outcomes = {"spam": 0, "ham": 0}
    for _ in range(230):
        for kind, words in (("spam", SPAM), ("ham", HAM)):
            raw = mail(words, user, rng=rng)
            outcomes[kind] += f.rspamd_learn(raw, kind, user, policy=f.ACTIVE) == "learned"
    assert min(outcomes.values()) >= 200, outcomes
    return user, redis_keys()


def test_greylisting_zeroes_following_mail_defect():
    user = address()
    scores = [f.rspamd_scan(suspicious(n, user), user, 100, bayes_user=user) for n in range(4)]
    assert scores[0] >= 4 and scores[1:] == [0, 0, 0], scores


def test_same_mail_scores_without_shared_envelope():
    """Control: the zero scores above come from greylisting, not from the mail."""
    user = address()
    for n in range(4):
        found = symbols(suspicious(n, user), user)
        assert sum(s["score"] for s in found.values()) >= 4


def test_existing_delivered_to_disables_trained_bayes_defect(trained):
    user, _ = trained
    assert "BAYES_SPAM" in symbols(mail(SPAM, user), user)
    assert "BAYES_HAM" in symbols(mail(HAM, user), user)
    alias = mail(SPAM, user, extra=f"Delivered-To: {address()}\r\n")
    assert "BAYES_SPAM" not in symbols(alias, user)


def test_deliver_to_request_header_selects_identity(trained):
    """Candidate fix: identity as an HTTP header, original message bytes untouched."""
    user, _ = trained
    alias = mail(SPAM, user, extra=f"Delivered-To: {address()}\r\n")
    assert "BAYES_SPAM" in symbols(alias, user, **{"Deliver-To": user})
    assert "BAYES_SPAM" not in symbols(alias, user, **{"Deliver-To": address()})


def test_non_ascii_recipient_is_never_scored_defect():
    raw = "To: m\u20acier@example.org\r\nMessage-ID: <x@example.com>\r\n\r\nHi\r\n".encode()
    recipient = f.first_recipient(raw, "u@example.org")
    assert f.rspamd_scan(raw, recipient, 100) is None


def test_inherited_fuzzy_key_is_rejected_defect():
    compose = ["docker", "compose", "-f", str(ROOT / "integration/compose.yml")]
    done = subprocess.run(
        [*compose, "exec", "-T", "rspamd", "rspamadm", "configtest"], capture_output=True, text=True
    )
    assert "bad encryption key" in done.stdout + done.stderr


def test_learned_tokens_expire_within_minutes_defect(trained):
    """expire = 0 is a zero-second TTL, not 'never'. Slow: up to six minutes."""
    _, before = trained
    deadline = time.time() + 360
    while time.time() < deadline and redis_keys() > before / 2:
        time.sleep(10)
    assert redis_keys() <= before / 2, (before, redis_keys())
