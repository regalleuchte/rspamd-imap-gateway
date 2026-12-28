# Rspamd IMAP Gateway

A self-hosted filter that checks mail **after delivery**. It reads messages from an existing IMAP mailbox, asks a local [Rspamd](https://rspamd.com/) instance for a score, and can move suspicious mail into a server-side folder. You keep your provider, clients and MX records. A notification can arrive before a message is filtered.

**Development baseline · unsuitable for live mailboxes.** The inherited `shadow` mode can create folders, train Bayes and move old mail to Trash. The first milestone makes observation genuinely read-only. Work with synthetic messages until the relevant acceptance tests pass.

This independent community fork starts at [marcelverdult/imap-spamfilter @ 74e5955](https://github.com/marcelverdult/imap-spamfilter/tree/74e5955cb6e4c5ede8279baca88bddc5e2c02f65). It has no affiliation with the Rspamd project. The upstream tag `v1.0.0` predates this fork.

## Start with the tests

Use Python 3.12 or newer in a clean checkout. The tests use temporary SQLite databases and simulated mail transactions. They require no mailbox credentials or running services.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q filter
```

The initial 24 tests include 13 characterization tests. Some pass when they reproduce a defect. See [baseline findings](docs/BASELINE.md) before interpreting the result.

## Where to start

| Document | Use it to |
| --- | --- |
| [AGENTS.md](AGENTS.md) | Follow the shared working agreement for people and development tools. |
| [Roadmap](ROADMAP.md) | Pick a milestone and check its acceptance criteria. |
| [Read-only mode](docs/01-READ-ONLY.md) | Implement the first change and verify it at the protocol boundary. |
| [Architecture](docs/ARCHITECTURE.md) | Understand mailbox state, trust boundaries and the proposed feedback policy. |
| [Contributing](CONTRIBUTING.md) | Prepare a focused change and report tests. |

## Deployment status

The previous image publishing workflow has been removed. The historical Compose example points to upstream images. The inherited Unraid installer downloads upstream configuration. Neither installs this fork. No release images or provider certifications are available yet. Do not run the inherited bootstrap or attach a production account.

## Licensing

The modified project is licensed under the [GNU Affero General Public License v3 only](LICENSE), SPDX `AGPL-3.0-only`. Upstream code retains its [MIT permissions](LICENSES/MIT.txt) and attribution to Marcel Verdult. See [NOTICE](NOTICE) for provenance and [Contributing](CONTRIBUTING.md) for distribution requirements.
