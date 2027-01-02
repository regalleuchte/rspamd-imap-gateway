# SPDX-License-Identifier: AGPL-3.0-only
"""Score existing mail and report numbers only. Changes and trains nothing.

    python evaluate.py files DIR [DIR ...]
    python evaluate.py account NAME FOLDER [FOLDER ...]
    python evaluate.py inspect NAME

`files` reads exported *.eml files and needs no account. `account` opens the
folders read-only, whatever the mode of the account is.

`inspect` scores nothing. It shows capabilities, folders and how the provider
writes delivery headers. Equal fingerprints before and after a run prove that
the messages and flags of a folder are unchanged.

The output never contains subjects, addresses, file names or symbol details.
Folders appear as given on the command line. `inspect` names only folders with
a special use and hosts of the provider domain.
"""

from __future__ import annotations

import argparse
import email
import email.policy
import hashlib
import ipaddress
import os
import random
import re
import stat
import statistics
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from imapclient.exceptions import IMAPClientAbortError, IMAPClientError

from filter import (
    CONFIG_PATH,
    MAX_FETCH_BYTES,
    Account,
    ReadOnlyClient,
    detect_delimiter,
    fetch_chunked,
    load_accounts,
    open_client,
    resolve_folder,
    rspamd_check,
)

MAX_MESSAGES = 1000
THRESHOLDS = range(4, 16)
BUCKETS = (0, 2, 4, 6, 8, 10, 15)
TOP_SYMBOLS = 15
# Consecutive failures after which Rspamd counts as unavailable.
GIVE_UP_AFTER = 5
# Selects no trained Bayes model. Files belong to no account.
FILE_IDENTITY = "evaluation"
# Old mail is old, that says nothing about spam. On arrival this was not there.
AGE_SYMBOL = "DATE_IN_PAST"

# RFC 6154
SPECIAL_USE = {"\\all", "\\archive", "\\drafts", "\\flagged", "\\junk", "\\sent", "\\trash"}
MAX_HOPS = 6
DELIVERY_HEADERS = ("Return-Path", "Authentication-Results", "Received-SPF", "ARC-Authentication-Results")


class RspamdUnavailable(Exception):
    pass


@dataclass
class Result:
    score: float  # without AGE_SYMBOL
    symbols: dict[str, float]
    when: datetime | None


@dataclass
class Folder:
    label: str
    found: int = 0
    too_large: int = 0
    failed: int = 0
    results: list[Result] = field(default_factory=list)

    @property
    def scores(self) -> list[float]:
        return sorted(r.score for r in self.results)


# A source yields one message at a time. None stands for one that is not readable.
Source = Iterator[tuple[bytes, datetime | None] | None]


def note(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def evaluate(folder: Folder, messages: Source, identity: str) -> None:
    misses = 0
    for n, item in enumerate(messages, 1):
        if n % 25 == 0:
            note(f"{folder.label}: {n} messages done")
        if item is None:
            folder.failed += 1
            continue
        raw, when = item
        reply = rspamd_check(raw, identity)
        if reply is None:
            folder.failed += 1
            misses += 1
            if misses == GIVE_UP_AFTER:
                raise RspamdUnavailable
            continue
        misses = 0
        score, symbols = reply
        # Rounded, so that float noise cannot push a score below a threshold.
        score = round(score - symbols.pop(AGE_SYMBOL, 0.0), 3)
        folder.results.append(Result(score, symbols, when))


# ----- files ----------------------------------------------------------------


def eml_files(directory: Path) -> list[Path]:
    """Regular *.eml files below the directory. Links are not followed."""
    found = []
    for parent, _, names in os.walk(directory):
        for name in names:
            path = Path(parent, name)
            # A leading dot marks macOS resource forks, which are not mail.
            if name.lower().endswith(".eml") and not name.startswith("."):
                if stat.S_ISREG(path.lstat().st_mode):
                    found.append(path)
    return sorted(found)


def file_messages(paths: list[Path], folder: Folder) -> Source:
    for path in paths:
        try:
            with path.open("rb") as file:
                raw = file.read(MAX_FETCH_BYTES + 1)
        except OSError:
            yield None
            continue
        if len(raw) > MAX_FETCH_BYTES:
            folder.too_large += 1
        elif not re.match(rb"[!-9;-~]+[ \t]*:", raw):  # does not start with a header
            yield None
        else:
            yield raw, sent_at(raw)


def sent_at(raw: bytes) -> datetime | None:
    match = re.search(rb"^Date:[ \t]*([^\r\n]+)", raw.split(b"\n\r\n")[0], re.IGNORECASE | re.MULTILINE)
    try:
        return parsedate_to_datetime(match[1].decode("ascii")) if match else None
    except ValueError:
        return None


def evaluate_files(directories: list[str], limit: int) -> tuple[list[Folder], bool]:
    folders, complete = [], True
    for name in directories:
        path = Path(name)
        paths = eml_files(path)
        if not paths:
            note(f"{name}: no .eml files found")
            complete = False
            continue
        folder = Folder(path.resolve().name, found=len(paths))
        folders.append(folder)
        # A fixed sample, because file names say nothing about age.
        sample = sorted(random.Random(0).sample(paths, min(limit, len(paths))))
        evaluate(folder, file_messages(sample, folder), FILE_IDENTITY)
    return folders, complete


# ----- account --------------------------------------------------------------


def find_account(config: str, name: str) -> Account | None:
    return next((a for a in load_accounts(Path(config)) if a.name == name), None)


def connect(acc: Account) -> ReadOnlyClient:
    client = open_client(acc, read_only=True)
    client.login(acc.user, acc.password)
    return client


def disconnect(client: ReadOnlyClient | None) -> None:
    try:
        if client is not None:
            client.logout()
    except Exception:  # noqa: BLE001 - nothing is left to lose
        pass


def account_messages(client: ReadOnlyClient, uids: list[int], folder: Folder) -> Source:
    for uid in uids:
        try:
            size = client.fetch([uid], [b"RFC822.SIZE"]).get(uid, {}).get(b"RFC822.SIZE")
            if size is not None and size > MAX_FETCH_BYTES:
                folder.too_large += 1
                continue
            data = client.fetch([uid], [b"BODY.PEEK[]", b"INTERNALDATE"]).get(uid, {})
        except IMAPClientAbortError:
            raise
        except IMAPClientError:
            yield None
            continue
        raw = data.get(b"BODY[]")
        yield (raw, data.get(b"INTERNALDATE")) if raw else None


def evaluate_account(acc: Account, names: list[str], limit: int) -> tuple[list[Folder], bool]:
    folders, complete, client = [], True, None
    try:
        client = connect(acc)
        delimiter = detect_delimiter(client)
        for name in names:
            try:
                client.select_folder(resolve_folder(name, delimiter), readonly=True)
                uids = sorted(client.search(["ALL"]))
            except IMAPClientAbortError:
                raise
            except IMAPClientError as ex:
                note(f"{name}: cannot be read ({type(ex).__name__})")
                complete = False
                continue
            folder = Folder(name, found=len(uids))
            folders.append(folder)
            evaluate(folder, account_messages(client, uids[-limit:], folder), acc.identity)
    finally:
        disconnect(client)
    return folders, complete


# ----- inventory ------------------------------------------------------------


def text(value: bytes | str) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def fingerprint(client: ReadOnlyClient, uids: list[int]) -> str:
    """Digest of all UIDs with their flags. \\Recent belongs to the session, not the mail."""
    digest = hashlib.sha256()
    for uid, data in sorted(fetch_chunked(client, uids, [b"FLAGS"]), key=lambda item: item[0]):
        flags = sorted({text(flag) for flag in data.get(b"FLAGS", ())} - {"\\Recent"})
        digest.update(f"{uid} {' '.join(flags)}\n".encode())
    return digest.hexdigest()[:16]


def inspect_folders(client: ReadOnlyClient, show_names: bool) -> bool:
    complete = True
    rows = [["folder", "use", "messages", "uidvalidity", "uidnext", "fingerprint"]]
    for number, (flags, _, name) in enumerate(client.list_folders(), 1):
        flags = {text(flag).lower() for flag in flags or ()}
        if flags & {"\\noselect", "\\nonexistent"}:
            continue
        name, use = text(name), " ".join(sorted(flags & SPECIAL_USE)).title()
        label = name if show_names or use or name.upper() == "INBOX" else f"folder-{number}"
        try:
            info = client.select_folder(name, readonly=True)
            uids = sorted(client.search(["ALL"]))
            rows.append([label, use or "-", str(len(uids)), str(info.get(b"UIDVALIDITY", "-")),
                         str(info.get(b"UIDNEXT", "-")), fingerprint(client, uids)])
        except IMAPClientAbortError:
            raise
        except IMAPClientError as ex:
            note(f"{label}: cannot be read ({type(ex).__name__})")
            complete = False
    table(rows)
    return complete


@dataclass(frozen=True)
class Provider:
    domains: tuple[str, ...]

    def names(self, host: str | None) -> str | None:
        """The host name if it belongs to the provider."""
        host = (host or "").strip("[]();,").rstrip(".").lower()
        if re.fullmatch(r"[a-z0-9._-]+", host) and any(host == d or host.endswith("." + d) for d in self.domains):
            return host
        return None


def address_kind(value: str) -> str:
    match = re.search(r"\[(?:IPv6:)?([0-9A-Fa-f:.]+)\]", value)
    try:
        address = ipaddress.ip_address(match[1]) if match else None
    except ValueError:
        address = None
    # Not is_global: documentation ranges stand for public addresses in tests.
    if address is None:
        return "no address"
    return "private" if any(address in net for net in PRIVATE if net.version == address.version) else "public"


PRIVATE = [ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "fc00::/7", "fe80::/10", "::1/128",
)]


def received_chain(values: list[str], provider: Provider) -> tuple[str, ...]:
    """Hops from the newest down to the one where the provider took over the message.

    Everything below was written by others and is left out.
    """
    hops = []
    for value in values[:MAX_HOPS]:
        value = " ".join(value.split(";")[0].split())
        source, _, rest = value.partition(" by ")
        source = source.removeprefix("from ")
        writer = provider.names(rest.split(" ")[0])
        protocol = re.search(r" with ([A-Z]{4,10})\b", " " + rest)
        origin, kind = provider.names(source.split(" ")[0]), address_kind(source)
        hop = f"from {origin or 'other host'} [{kind}] by {writer or 'other host'}"
        if protocol and protocol[1] in ("SMTP", "ESMTP", "ESMTPS", "ESMTPA", "ESMTPSA", "LMTP", "LMTPS", "LMTPA"):
            hop += f" with {protocol[1]}"
        if writer and not origin and kind == "public":
            return (*hops, hop + "  <- sender")
        hops.append(hop)
    return (*hops, "no border found")


def address_relation(value: str, login: str) -> str:
    address = (parseaddr(value)[1] or value).strip("<> ").casefold()
    if address == login.casefold():
        return "login"
    return "same domain" if address.partition("@")[2] == login.casefold().partition("@")[2] else "other domain"


def inspect_headers(client: ReadOnlyClient, acc: Account, provider: Provider, prefix: str, sample: int) -> None:
    client.select_folder(resolve_folder(acc.inbox, detect_delimiter(client)), readonly=True)
    uids = sorted(client.search(["ALL"]))[-sample:]
    chains, relations, names = Counter(), Counter(), Counter()
    for _, data in fetch_chunked(client, uids, [b"BODY.PEEK[HEADER]"]):
        header = email.message_from_bytes(data.get(b"BODY[HEADER]") or b"", policy=email.policy.compat32)
        chains[received_chain([str(v) for v in header.get_all("Received", [])], provider)] += 1
        # Only the newest. Older ones stem from a forwarding server.
        delivered = header.get("Delivered-To")
        relations["missing" if delivered is None else address_relation(str(delivered), acc.user)] += 1
        names.update({
            symbol_name(name.replace("-", "_")).replace("_", "-") for name in header.keys()
            if name.lower() in map(str.lower, DELIVERY_HEADERS)
            or (prefix and name.lower().startswith(prefix.lower()))
        })
    total = sum(chains.values())
    print(f"Delivery headers of the newest {total} messages in the inbox\n")
    order = ("login", "same domain", "other domain", "missing")
    print("Delivered-To: " + (", ".join(f"{kind} {relations[kind]}" for kind in order if relations[kind]) or "-") + "\n")
    if names:
        table([["header", "messages"], *([name, str(n)] for name, n in sorted(names.items()))])
    for chain, n in chains.most_common():
        print(f"Received, newest first, {n} of {total} messages")
        for number, hop in enumerate(chain, 1):
            print(f"  {number}  {hop}" if hop != "no border found" else f"  {hop}")
        print()


def inspect_account(acc: Account, args: argparse.Namespace) -> bool:
    client = None
    try:
        client = connect(acc)
        print("capabilities: " + " ".join(sorted(map(text, client.capabilities()))))
        print(f"delimiter: {detect_delimiter(client)}\n")
        complete = inspect_folders(client, args.show_names)
        provider = Provider(tuple(d.strip(".").lower() for d in args.provider_domain))
        inspect_headers(client, acc, provider, args.header_prefix, args.sample)
        return complete
    finally:
        disconnect(client)


# ----- report ---------------------------------------------------------------


def table(rows: list[list[str]]) -> None:
    widths = [max(map(len, column)) for column in zip(*rows)]
    for cells in rows:
        first, *rest = (cell.ljust(w) if n == 0 else cell.rjust(w)
                        for n, (cell, w) in enumerate(zip(cells, widths)))
        print("  ".join([first, *rest]).rstrip())
    print()


def share(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "-"


def counts(folders: list[Folder], matches: Callable[[float], bool]) -> list[str]:
    cells = []
    for folder in folders:
        hits = sum(map(matches, folder.scores))
        cells += [str(hits), share(hits, len(folder.scores))]
    return cells


def symbol_name(name: str) -> str:
    return re.sub(r"\W", "?", name, flags=re.ASCII)


def report(folders: list[Folder], outliers: int) -> None:
    print("Messages. Scores leave out the symbol DATE_IN_PAST, which only reflects age.\n")
    rows = [["folder", "found", "scored", "too-large", "failed", "median", "p90", "max"]]
    for folder in folders:
        scores = folder.scores
        stats = ["-"] * 3
        if scores:
            p90 = scores[min(len(scores) - 1, int(0.9 * len(scores)))]
            stats = [f"{v:.1f}" for v in (statistics.median(scores), p90, scores[-1])]
        rows.append([folder.label, *map(str, (folder.found, len(scores), folder.too_large, folder.failed)), *stats])
    table(rows)

    header = [cell for folder in folders for cell in (folder.label, "")]
    print("Messages with a score in this range\n")
    edges = [float("-inf"), *BUCKETS, float("inf")]
    names = [f"<{BUCKETS[0]}", *(f"{a}..{b}" for a, b in zip(BUCKETS, BUCKETS[1:])), f">={BUCKETS[-1]}"]
    table([["score", *header]] + [
        [name, *counts(folders, lambda score, a=a, b=b: a <= score < b)]
        for name, a, b in zip(names, edges, edges[1:])
    ])

    print("Messages at or above a threshold\n")
    table([["threshold", *header]] + [
        [str(limit), *counts(folders, lambda score, limit=limit: score >= limit)] for limit in THRESHOLDS
    ])

    for folder in folders:
        total = len(folder.results)
        seen = Counter(name for r in folder.results for name, points in r.symbols.items() if points)
        if seen:
            print(f"Most frequent symbols in {folder.label}: share of messages, mean points\n")
            rows = []
            for name, n in seen.most_common(TOP_SYMBOLS):
                points = sum(r.symbols.get(name, 0.0) for r in folder.results) / n
                rows.append([symbol_name(name), share(n, total), f"{points:+.2f}"])
            table(rows)
        refused = {name for r in folder.results for name in r.symbols if re.search("_BLOCKED|TEMPFAIL", name)}
        if refused:
            print(f"Lookups refused or failed in {folder.label}, scores are incomplete: "
                  f"{', '.join(sorted(map(symbol_name, refused)))}\n")
        if outliers:
            ordered = sorted(folder.results, key=lambda r: r.score)
            print(f"Lowest and highest scores in {folder.label}\n")
            picked = ordered if len(ordered) <= 2 * outliers else ordered[:outliers] + ordered[-outliers:]
            for r in picked:
                when = r.when.strftime("%Y-%m-%d %H:%M") if r.when else "no date"
                names = sorted((n for n, p in r.symbols.items() if p), key=lambda n: -abs(r.symbols[n]))
                print(f"{r.score:6.1f}  {when}  {' '.join(map(symbol_name, names))}")
            print()


# ----- command line ---------------------------------------------------------


def message_limit(text: str) -> int:
    value = int(text)
    if not 1 <= value <= MAX_MESSAGES:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_MESSAGES}")
    return value


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    scoring = argparse.ArgumentParser(add_help=False)
    scoring.add_argument("--limit", type=message_limit, default=200, help="messages per folder (default 200)")
    scoring.add_argument("--outliers", type=int, default=0, metavar="N",
                         help="also list date, score and symbols of the N lowest and highest")
    login = argparse.ArgumentParser(add_help=False)
    login.add_argument("--config", default=str(CONFIG_PATH))
    login.add_argument("name", help="account name in accounts.yml")

    files = commands.add_parser("files", parents=[scoring], help="score exported .eml files")
    files.add_argument("directory", nargs="+")
    account = commands.add_parser("account", parents=[scoring, login], help="score IMAP folders")
    account.add_argument("folder", nargs="+")
    look = commands.add_parser("inspect", parents=[login], help="describe the account, score nothing")
    look.add_argument("--show-names", action="store_true", help="name every folder")
    look.add_argument("--provider-domain", action="append", default=[], metavar="DOMAIN",
                      help="show host names of this domain in Received headers, repeatable")
    look.add_argument("--header-prefix", default="", metavar="PREFIX",
                      help="also count headers whose name starts like this")
    look.add_argument("--sample", type=message_limit, default=20, help="messages to read headers from (default 20)")
    return parser.parse_args(argv)


def run(args: argparse.Namespace) -> int:
    if args.command == "files":
        folders, complete = evaluate_files(args.directory, args.limit)
    else:
        acc = find_account(args.config, args.name)
        if acc is None:
            note("unknown account")
            return 2
        if args.command == "inspect":
            return 0 if inspect_account(acc, args) else 1
        folders, complete = evaluate_account(acc, args.folder, args.limit)
    if folders:
        report(folders, max(0, args.outliers))
    return 0 if complete and not any(f.failed for f in folders) else 1


def main(argv: list[str] | None = None) -> int:
    args = parse(argv)
    try:
        return run(args)
    except RspamdUnavailable:
        note(f"stopped: Rspamd failed {GIVE_UP_AFTER} times in a row")
    except Exception as ex:  # noqa: BLE001
        # Only the type. Error texts can quote a login or a message.
        note(f"stopped: {type(ex).__name__}")
    return 3


if __name__ == "__main__":
    sys.exit(main())
