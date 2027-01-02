# SPDX-License-Identifier: AGPL-3.0-only
"""The learning trial never judges a mail with a model that knows it, and applies its fixed limits."""

import random
import re
from pathlib import Path

import pytest
import test_imap_baseline as base

import learning_trial as trial  # after the helpers, which set STATE_DIR

f = base.f
SECRET = "zebra"  # appears wherever mail content could leak from


def message(kind, n, day, word, flag=""):
    received = f"Received: from {SECRET}.example.com by mx.example.org with ESMTPS;\r\n\t{day}\r\n" if day else ""
    return (
        f"{received}Received: from x by y; Mon, 01 Jan 1990 00:00:00 +0000\r\n{flag}From: {SECRET}@example.com\r\n"
        f"Date: Mon, 01 Jan 2035 00:00:00 +0000\r\nSubject: {SECRET}\r\nX-N: {kind}{n}\r\n\r\n{word} {SECRET}\r\n"
    ).encode()


def day(n):
    return f"{n % 28 + 1:02d} {('Jan', 'Feb', 'Mar', 'Apr', 'May')[n // 28]} 2026 12:00:00 +0000"


class Rspamd:
    """Knows a mail by its first body word once that word was learned."""

    def __init__(self):
        self.learned, self.runs, self.checked, self.fail = {}, [], [], lambda raw: False
        self.outcome = lambda raw: "learned"

    def forget(self):
        self.learned = {}
        self.runs.append((self.learned, []))

    def learn(self, raw, kind, user, *, policy):
        assert policy.learn
        outcome = self.outcome(raw)
        if outcome == "learned":
            self.learned[raw] = kind
        return outcome

    def check(self, raw, user, url=None):
        if self.fail(raw):
            return None
        if url is None:
            self.checked.append(raw)
            return 3.0, {"DATE_IN_PAST": 1.0, "OTHER": 2.0}
        assert raw not in self.learned, "judged by a model that learned this mail"
        self.runs[-1][1].append(raw)
        word = raw.split(b"\r\n\r\n")[1].split()[0]
        votes = [kind for known, kind in self.learned.items() if known.split(b"\r\n\r\n")[1].split()[0] == word]
        if not votes:
            return 50.0, {"UNRELATED": 50.0}
        spam = votes.count("spam") / len(votes)
        return 50.0, {"BAYES_SPAM": 5.0} if spam > 0.5 else {"BAYES_HAM": -3.0}


@pytest.fixture
def rspamd(monkeypatch):
    fake = Rspamd()
    monkeypatch.setattr(trial, "rspamd_check", fake.check)
    monkeypatch.setattr(trial, "rspamd_learn", fake.learn)
    monkeypatch.setattr(trial, "forget", fake.forget)
    monkeypatch.setattr(trial, "RETRY_WAIT", 0)
    monkeypatch.setenv("TRIAL_SCAN_URL", "http://trial.invalid/checkv2")
    return fake


@pytest.fixture
def folders(tmp_path):
    """100 wanted and 80 unwanted messages. File names do not follow their age."""
    names = random.Random(3).sample(range(1000), 1000)

    def write(kind, n, **kwargs):
        (tmp_path / kind).mkdir(exist_ok=True)
        raw = message(kind, n, **{"day": day(n), "word": "offer" if kind == "spam" else "minutes", **kwargs})
        (tmp_path / kind / f"{SECRET}{names.pop()}.eml").write_bytes(raw)

    write.path = tmp_path
    for n in range(100):
        write("ham", n)
    for n in range(80):
        write("spam", n)
    return write


@pytest.fixture
def run(folders, rspamd, capsys):
    def run(*options):
        code = trial.main([*options, str(folders.path / "ham"), str(folders.path / "spam")])
        out, err = capsys.readouterr()
        assert SECRET not in out + err
        return code, out, err

    return run


def number(raw):
    return int(re.search(rb"X-N: \w+?(\d+)\r", raw)[1])


# ----- separation -----------------------------------------------------------


def test_the_older_half_teaches_and_the_newer_half_is_judged(run, rspamd):
    """Age comes from the newest Received header. The sender chooses Date and the older ones."""
    assert run()[0] == 0
    learned, judged = rspamd.runs[0]
    for kind, half in ((b"ham", 50), (b"spam", 40)):
        assert {number(r) for r in learned if b"X-N: " + kind in r} == set(range(half))
        assert {number(r) for r in judged if b"X-N: " + kind in r} == set(range(half, 2 * half))


def test_in_turns_every_mail_is_judged_exactly_once(run, rspamd):
    run()
    folds = rspamd.runs[1:6]
    judged = [raw for _, part in folds for raw in part]
    assert len(judged) == len(set(judged)) == 180
    for learned, part in folds:
        assert len(learned) + len(part) == 180
        assert sum(b"X-N: spam" in r for r in part) == 16 and sum(b"X-N: ham" in r for r in part) == 20


def test_mail_without_arrival_date_is_left_out_of_the_split_by_time_only(run, rspamd, folders):
    # Not even the older Received header counts, its date is the sender's.
    folders("ham", 130, day="no date")
    out = run()[1]
    assert not [r for part in rspamd.runs[0] for r in part if b"X-N: ham130" in r]
    assert sum(b"X-N: ham130" in r for _, part in rspamd.runs[1:6] for r in part) == 1
    assert "1 message without arrival date" in out


def test_labels_are_true_except_in_the_control(run, rspamd):
    run()
    assert len(rspamd.runs) == 7
    for n, (learned, _) in enumerate(rspamd.runs):
        wrong = sum(kind.encode() not in re.search(rb"X-N: \w+", raw)[0] for raw, kind in learned.items())
        assert (wrong > 20) if n == 6 else wrong == 0
    kinds = list(rspamd.runs[6][0].values())
    assert kinds.count("spam") == 40 and kinds.count("ham") == 50


# ----- result ---------------------------------------------------------------


def test_useful_training_is_reported(run):
    code, out, _ = run()
    assert code == 0
    # 2 points without and 7 with training, wanted mail drops to -1.
    assert re.search(r"^by time +0\.0% +100\.0% ", out, re.MULTILINE)
    assert re.search(r"^in turns +0\.0% +100\.0% ", out, re.MULTILINE)
    assert "Result that counts: 100.0%" in out
    # Without DATE_IN_PAST, which would add a point.
    assert re.findall(r"^[23] +(\d+) .*", out, re.MULTILINE) == ["50", "0", "100", "0"]


def test_the_worse_of_both_results_counts(run, folders, rspamd):
    # The newest spam reads like wanted mail. It is half of the newer half, but a quarter of all.
    for path in (folders.path / "spam").iterdir():
        path.unlink()
    for n in range(80):
        folders("spam", n, word="offer" if n < 60 else "minutes")
    out = run()[1]
    assert re.search(r"^by time +0\.0% +50\.0% ", out, re.MULTILINE)
    assert re.search(r"^in turns +0\.0% +75\.0% ", out, re.MULTILINE)
    assert "Result that counts: 50.0%" in out


@pytest.mark.parametrize(("ham", "allowed"), [(499, 0), (500, 1), (999, 1), (1000, 2)])
def test_one_false_alarm_in_500_is_allowed(ham, allowed):
    scores = [0.0] * (ham - 5) + [6.0, 6.5, 7.0, 7.5, 8.0]
    limit, hits, alarms = trial.best([0.0, 6.2, 7.2, 7.7, 9.0], scores)
    assert alarms == allowed
    assert (limit, hits) == {0: (8.5, 1), 1: (8.0, 1), 2: (7.5, 2)}[allowed]


def test_no_threshold_fits():
    assert trial.best([30.0], [30.0] * 10) == (None, 0, 0)


def test_measurement_is_void_if_wrong_labels_work_too(run, rspamd, monkeypatch):
    check = rspamd.check

    def cheating(raw, user, url=None):
        score, symbols = check(raw, user, url)
        return (score, {"BAYES_SPAM": 5.0} if b"X-N: spam" in raw else {"BAYES_HAM": -3.0}) if url else (score, symbols)

    monkeypatch.setattr(trial, "rspamd_check", cheating)
    code, out, err = run()
    assert code == 1 and "Result that counts" not in out and "control" in err


def test_comparison_with_the_provider(run, folders):
    for n in range(80, 90):
        folders("spam", n, flag="X-Provider-Flag: YES\r\n", word="offer")
    folders("spam", 90, flag="X-Provider-Flag: NO\r\n", word="offer")
    out = run("--provider-flag", "X-Provider-Flag")[1]
    assert re.search(r"^in turns +91 +10 +81$", out, re.MULTILINE)
    assert "provider" not in run()[1].lower()


# ----- no half results ------------------------------------------------------


def test_a_short_outage_is_bridged(run, rspamd):
    seen = []
    rspamd.fail = lambda raw: number(raw) == 7 and (seen.append(raw), seen.count(raw) < 3)[1]
    assert run()[0] == 0


@pytest.mark.parametrize("trained", [False, True])
def test_stops_if_a_message_is_not_scored(run, rspamd, trained):
    rspamd.fail = lambda raw: number(raw) == 70 and bool(rspamd.runs) == trained
    code, out, err = run()
    assert code == 1 and "Result" not in out and "not scored" in err


@pytest.mark.parametrize(("outcome", "reason"), [("declined", "too few"), ("error", "not learned")])
def test_stops_if_too_little_was_learned(run, rspamd, outcome, reason):
    rspamd.outcome = lambda raw: outcome if b"X-N: spam" in raw and number(raw) >= 20 else "learned"
    code, out, err = run()
    assert code == 1 and "Result" not in out and reason in err


def test_stops_if_the_model_never_answers(run, rspamd, monkeypatch):
    monkeypatch.setattr(trial, "rspamd_check", lambda raw, user, url=None: (1.0, {"OTHER": 1.0}))
    code, out, err = run()
    assert code == 1 and "no answer from the trained model" in err


@pytest.mark.parametrize("content", [b"no header\r\n", b"A: b\r\n\r\n" + b"x" * (5 * 2**20)])
def test_stops_before_scoring_if_a_file_is_unusable(run, rspamd, folders, content):
    (folders.path / "ham" / f"{SECRET}.eml").write_bytes(content)
    code, _, err = run()
    assert code == 1 and "1 file" in err and not rspamd.checked


def test_an_undecided_step_is_no_error(run, rspamd, monkeypatch):
    check = rspamd.check
    silent = lambda raw, user, url=None: (1.0, {}) if url and len(rspamd.runs) in (3, 7) else check(raw, user, url)  # noqa: E731
    monkeypatch.setattr(trial, "rspamd_check", silent)
    assert run()[0] == 0


def test_errors_show_only_their_type(run, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError(SECRET)

    monkeypatch.setattr(trial, "rspamd_learn", broken)
    code, _, err = run()
    assert code == 3 and "stopped: ValueError" in err


def test_replies_of_rspamd_are_not_quoted(run, monkeypatch, caplog):
    class Refusal:
        status_code, text = 500, SECRET

    monkeypatch.setattr(trial, "rspamd_learn", f.rspamd_learn)
    monkeypatch.setattr(f.requests, "post", lambda *args, **kwargs: Refusal())
    code, _, err = run()
    assert code == 1 and "not learned" in err and SECRET not in caplog.text


def test_minimum_matches_the_configuration():
    config = (Path(__file__).parents[1] / "deploy/trial/classifier-bayes.conf").read_text()
    assert re.search(r"^min_learns = (\d+);", config, re.MULTILINE)[1] == str(trial.MIN_LEARNED)


def test_trained_model_is_asked_at_its_own_address(monkeypatch):
    asked = []

    class Reply:
        def raise_for_status(self): pass
        def json(self): return {"score": 1, "symbols": {}}

    monkeypatch.setattr(f.requests, "post", lambda url, **kwargs: asked.append(url) or Reply())
    f.rspamd_check(b"", "u", "http://trial.invalid/checkv2")
    f.rspamd_check(b"", "u")
    assert asked == ["http://trial.invalid/checkv2", f.RSPAMD_SCAN_URL]
