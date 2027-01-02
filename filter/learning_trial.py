# SPDX-License-Identifier: AGPL-3.0-only
"""Measure on exported mail whether training would help. Touches no mailbox.

    python learning_trial.py [--provider-flag HEADER] HAM SPAM

HAM and SPAM are folders with *.eml files. A separate Rspamd learns a part of
them and judges the rest. The limits below were set before the first run.

Needs its own Rspamd and Redis, see the profile `trial` in compose.yml. That
Redis is emptied before every step. Prints numbers only, no mail content.
"""

from __future__ import annotations

import argparse
import logging
import os
import random
import re
import socket
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import TypeVar

from evaluate import AGE_SYMBOL, FILE_IDENTITY, Folder, eml_files, file_messages, note, share, table
from filter import ACTIVE, rspamd_check, rspamd_learn

# One false alarm in this many wanted messages is allowed.
HAM_PER_FALSE_ALARM = 500
LIMITS = [n / 2 for n in range(41)]  # thresholds 0 to 20
FOLDS = 5
# Must match min_learns in deploy/trial/classifier-bayes.conf.
MIN_LEARNED = 30
# With meaningless labels the detection rate may not rise by more than this.
CONTROL_MARGIN = 0.15
TRIES, RETRY_WAIT, WORKERS = 3, 2.0, 4

T = TypeVar("T")


class Incomplete(Exception):
    """A partial result would mislead. The text is shown, so it holds no mail content."""


@dataclass(eq=False)
class Mail:
    path: Path
    spam: bool
    arrived: datetime | None
    flagged: bool  # by the provider
    base: float = 0.0  # score without training


@dataclass
class Outcome:
    label: str
    tested: list[tuple[Mail, float]]  # with the score after training
    learned: Counter[str]

    def scores(self, spam: bool, trained: bool) -> list[float]:
        return [score if trained else mail.base for mail, score in self.tested if mail.spam == spam]

    def best(self, trained: bool) -> tuple[float | None, int, int]:
        return best(self.scores(True, trained), self.scores(False, trained))

    def rate(self, trained: bool) -> float:
        return self.best(trained)[1] / len(self.scores(True, trained))


def best(spam: list[float], ham: list[float]) -> tuple[float | None, int, int]:
    """Lowest threshold within the allowed false alarms, its detections and its false alarms."""
    for limit in LIMITS:
        alarms = sum(score >= limit for score in ham)
        if alarms <= len(ham) // HAM_PER_FALSE_ALARM:
            return limit, sum(score >= limit for score in spam), alarms
    return None, 0, 0


# ----- messages -------------------------------------------------------------


def arrived_at(head: bytes) -> datetime | None:
    """Date of the newest Received header. The sender controls Date and all older ones."""
    match = re.search(rb"^Received:((?:.*)(?:\n[ \t].*)*)", head, re.IGNORECASE | re.MULTILINE)
    try:
        when = parsedate_to_datetime(match[1].rpartition(b";")[2].decode("ascii").strip()) if match else None
    except ValueError:
        return None
    return when.replace(tzinfo=timezone.utc) if when and when.tzinfo is None else when


def read(path: Path) -> bytes | None:
    item = next(file_messages([path], Folder("")), None)
    return item[0] if item else None


def load(directory: str, spam: bool, flag: str | None) -> list[Mail]:
    mails, unusable = [], 0
    for path in eml_files(Path(directory)):
        raw = read(path)
        if raw is None:
            unusable += 1
            continue
        head = re.split(rb"\r?\n\r?\n", raw, maxsplit=1)[0]
        flagged = bool(flag and re.search(rb"^%s:[ \t]*yes\b" % re.escape(flag.encode()), head, re.I | re.M))
        mails.append(Mail(path, spam, arrived_at(head), flagged))
    if unusable:
        raise Incomplete(f"{unusable} file{'s' * (unusable > 1)} unreadable, too large or not a message")
    return mails


# ----- Rspamd ---------------------------------------------------------------


def persist(call: Callable[[], T], good: Callable[[T], bool]) -> T | None:
    for attempt in range(TRIES):
        if attempt:
            time.sleep(RETRY_WAIT)
        if good(result := call()):
            return result
    return None


def symbols_of(mail: Mail, url: str | None = None) -> tuple[float, dict[str, float]]:
    raw = read(mail.path)
    reply = raw and persist(lambda: rspamd_check(raw, FILE_IDENTITY, url), lambda r: r is not None)
    if not reply:
        raise Incomplete("a message was not scored")
    return reply


def score_untrained(mail: Mail) -> None:
    score, symbols = symbols_of(mail)
    mail.base = round(score - symbols.get(AGE_SYMBOL, 0.0), 3)


def each(work: Callable[[Mail], T], mails: list[Mail]) -> list[T]:
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(work, mails))


def forget() -> None:
    """Empty the Redis of the trial, so that no step knows what an earlier one learned."""
    host, _, port = os.environ["TRIAL_REDIS"].partition(":")
    with socket.create_connection((host, int(port)), timeout=10) as connection:
        connection.sendall(b"FLUSHALL\r\n")
        if not connection.recv(64).startswith(b"+OK"):
            raise Incomplete("the trial database was not emptied")


def learn(lessons: Iterable[tuple[Mail, bool]]) -> Counter[str]:
    done: Counter[str] = Counter()
    for mail, spam in lessons:
        raw, kind = read(mail.path), "spam" if spam else "ham"
        outcome = raw and persist(
            lambda: rspamd_learn(raw, kind, FILE_IDENTITY, policy=ACTIVE), lambda r: r != "error"  # noqa: B023
        )
        if not outcome:
            raise Incomplete("a message was not learned")
        done[kind if outcome == "learned" else "refused"] += 1
    if min(done["spam"], done["ham"]) < MIN_LEARNED:
        raise Incomplete(f"too few messages learned: {done['spam']} spam, {done['ham']} ham")
    return done


def judge(lessons: list[tuple[Mail, bool]], tests: list[Mail]) -> tuple[list[tuple[Mail, float]], Counter[str]]:
    """Teach an empty model and add its points to the scores of other messages."""
    assert not {mail for mail, _ in lessons} & set(tests)
    forget()
    learned = learn(random.Random(0).sample(lessons, len(lessons)))

    def bayes(mail: Mail) -> dict[str, float]:
        symbols = symbols_of(mail, os.environ["TRIAL_SCAN_URL"])[1]
        return {name: points for name, points in symbols.items() if name in ("BAYES_SPAM", "BAYES_HAM")}

    points = each(bayes, tests)
    # The model stays silent if it is undecided or finds too few known words.
    learned["answers"] = sum(map(bool, points))
    return [(mail, round(mail.base + sum(p.values()), 3)) for mail, p in zip(tests, points)], learned


# ----- procedure ------------------------------------------------------------


def truth(mails: Iterable[Mail]) -> list[tuple[Mail, bool]]:
    return [(mail, mail.spam) for mail in mails]


def by_time(groups: list[list[Mail]]) -> tuple[list[Mail], list[Mail]]:
    older, newer = [], []
    for group in groups:
        dated = sorted((m for m in group if m.arrived), key=lambda m: m.arrived)
        older += dated[:len(dated) // 2]
        newer += dated[len(dated) // 2:]
    return older, newer


def meaningless(mails: list[Mail]) -> list[tuple[Mail, bool]]:
    """As many spam labels as before, but the same share of them in both groups."""
    spam_share = sum(m.spam for m in mails) / len(mails)
    lessons = []
    for spam in (True, False):
        group = [m for m in mails if m.spam == spam]
        marked = set(random.Random(1).sample(group, round(spam_share * len(group))))
        lessons += [(m, m in marked) for m in group]
    return lessons


def run(args: argparse.Namespace) -> None:
    groups = [load(args.ham, False, args.provider_flag), load(args.spam, True, args.provider_flag)]
    mails = [mail for group in groups for mail in group]
    undated = sum(not m.arrived for m in mails)
    print(f"{len(groups[0])} ham and {len(groups[1])} spam. {undated} message{'s' * (undated != 1)} "
          "without arrival date, left out of the split by time.\n")
    note("scoring without training")
    each(score_untrained, mails)

    note("learning the older half")
    older, newer = by_time(groups)
    timed = Outcome("by time", *judge(truth(older), newer))

    fold_of = {}
    for group in groups:
        for n, mail in enumerate(random.Random(2).sample(group, len(group))):
            fold_of[mail] = n % FOLDS
    tested, learned = [], Counter()
    for fold in range(FOLDS):
        note(f"learning in turns, {fold + 1} of {FOLDS}")
        part, done = judge(truth(m for m in mails if fold_of[m] != fold), [m for m in mails if fold_of[m] == fold])
        tested += part
        learned += done
    turns = Outcome("in turns", tested, learned)

    if not all(outcome.learned["answers"] for outcome in (timed, turns)):
        raise Incomplete("no answer from the trained model")
    note("learning the older half with meaningless labels")
    control = Outcome("control", *judge(meaningless(older), newer))
    report([timed, turns], control, bool(args.provider_flag))


# ----- report ---------------------------------------------------------------


def percent(value: float) -> str:
    return f"{100 * value:.1f}%"


def report(outcomes: list[Outcome], control: Outcome, provider: bool) -> None:
    for outcome in outcomes:
        print(f"Messages at or above a threshold, {outcome.label}\n")
        groups = [outcome.scores(spam, trained) for spam in (False, True) for trained in (False, True)]
        rows = [["threshold", "ham untrained", "", "ham trained", "", "spam untrained", "", "spam trained", ""]]
        for limit in range(16):
            hits = [(sum(score >= limit for score in scores), len(scores)) for scores in groups]
            rows.append([str(limit), *(cell for n, whole in hits for cell in (str(n), share(n, whole)))])
        table(rows)

    print("Learned messages, and tested messages about which the model had an opinion. In turns: sum of all steps.\n")
    table([["", "spam", "ham", "refused", "opinions"]] + [
        [o.label, *(str(o.learned[k]) for k in ("spam", "ham", "refused", "answers"))] for o in [*outcomes, control]
    ])

    print(f"Detected spam with at most 1 false alarm in {HAM_PER_FALSE_ALARM} ham\n")
    rows = [["", "untrained", "trained", "threshold", "false alarms", "spam tested", "ham tested"]]
    for outcome in [*outcomes, control]:
        limit, _, alarms = outcome.best(True)
        rows.append([outcome.label, percent(outcome.rate(False)), percent(outcome.rate(True)),
                     "-" if limit is None else str(limit), str(alarms),
                     str(len(outcome.scores(True, True))), str(len(outcome.scores(False, True)))])
    table(rows)

    if control.rate(True) > control.rate(False) + CONTROL_MARGIN:
        raise Incomplete("void: the control with meaningless labels detects spam too")

    if provider:
        print("Spam marked by the provider, and spam that only the trained filter detects\n")
        rows = [["", "spam tested", "provider", "additional"]]
        for outcome in outcomes:
            limit = outcome.best(True)[0]
            spam = [(mail, score) for mail, score in outcome.tested if mail.spam]
            extra = sum(limit is not None and score >= limit and not mail.flagged for mail, score in spam)
            rows.append([outcome.label, str(len(spam)), str(sum(mail.flagged for mail, _ in spam)), str(extra)])
        table(rows)
    print(f"Result that counts: {percent(min(o.rate(True) for o in outcomes))}, the worse of both")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider-flag", metavar="HEADER", help="header in which the provider marks spam with YES")
    parser.add_argument("ham")
    parser.add_argument("spam")
    args = parser.parse_args(argv)
    # Warnings of the service can quote replies.
    logging.getLogger("filter").setLevel(logging.CRITICAL + 1)
    try:
        run(args)
        return 0
    except Incomplete as ex:
        note(f"stopped: {ex}")
        return 1
    except Exception as ex:  # noqa: BLE001
        # Only the type. Error texts can quote a message or a file name.
        note(f"stopped: {type(ex).__name__}")
        return 3


if __name__ == "__main__":
    sys.exit(main())
