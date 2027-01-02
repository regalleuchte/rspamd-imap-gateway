# Rspamd IMAP Gateway

A self-hosted filter that checks mail **after delivery**. It reads messages from an existing IMAP mailbox, asks a local [Rspamd](https://rspamd.com/) instance for a score, and can move suspicious mail into a server-side folder. You keep your provider, clients and MX records. A notification can arrive before a message is filtered.

**Development baseline · unsuitable for live mailboxes.** The default `shadow` mode now only reads inbox and spam folder and scores new mail. It cannot change the mailbox or request training. Each score now belongs to its message, but detection quality on real mail is untested. The [observation pilot](docs/03-OBSERVATION-PILOT.md) measures it. Until its result is known, use exported mail or a disposable account.

This independent community fork starts at [marcelverdult/imap-spamfilter @ 74e5955](https://github.com/marcelverdult/imap-spamfilter/tree/74e5955cb6e4c5ede8279baca88bddc5e2c02f65). It has no affiliation with the Rspamd project. The upstream tag `v1.0.0` predates this fork.

## Start with the tests

Use Python 3.12 or newer in a clean checkout. The container runs Python 3.14. The tests use temporary SQLite databases and simulated mail transactions. They require no mailbox credentials or running services.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q filter
```

The tests in `filter/` include characterization tests of inherited behavior and the [observation tests](filter/test_observation_end_to_end.py) that hold `shadow` to read-only access. The [integration tests](integration/test_rspamd_baseline.py) use a real Rspamd in Docker. Commands are in [AGENTS.md](AGENTS.md). Some tests in `filter/` pass when they reproduce a defect. See [baseline findings](docs/BASELINE.md) before interpreting the result.

## Where to start

| Document | Use it to |
| --- | --- |
| [AGENTS.md](AGENTS.md) | Follow the shared working agreement for people and development tools. |
| [Roadmap](ROADMAP.md) | Pick a milestone and check its acceptance criteria. |
| [Read-only mode](docs/01-READ-ONLY.md) | See what observation guarantees, its limits and how to upgrade or roll back. |
| [Trustworthy scores](docs/02-TRUSTWORTHY-SCORES.md) | See what a score contains, which lookups leave the host and how to upgrade or roll back. |
| [Observation pilot](docs/03-OBSERVATION-PILOT.md) | Score your own mail without changing it, and see what the result means. |
| [Architecture](docs/ARCHITECTURE.md) | Understand mailbox state, trust boundaries and the proposed feedback policy. |
| [Contributing](CONTRIBUTING.md) | Prepare a focused change and report tests. |

## Deployment status

The previous image publishing workflow has been removed. The historical Compose example points to upstream images. The inherited Unraid installer downloads upstream configuration. Neither installs this fork. [compose.yml](compose.yml) builds and runs this fork for the observation pilot only. No release images or provider certifications are available yet. Do not run the inherited bootstrap or attach a production account.

## Licensing

The modified project is licensed under the [GNU Affero General Public License v3 only](LICENSE), SPDX `AGPL-3.0-only`. Upstream code retains its [MIT permissions](LICENSES/MIT.txt) and attribution to Marcel Verdult. See [NOTICE](NOTICE) for provenance and [Contributing](CONTRIBUTING.md) for distribution requirements.
