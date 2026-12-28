# Working on Rspamd IMAP Gateway

This file applies to the whole repository. It is the shared working agreement for human contributors and automation. Keep it usable with a text editor, Git, Python and a shell. Do not require a particular assistant, IDE, plugin, hosted runner or memory of earlier conversations.

## Before editing

1. Read the user request and check `git status --short --branch`. Preserve unrelated work. Inspect the relevant implementation and tests.
2. Read [ROADMAP.md](ROADMAP.md) and [docs/BASELINE.md](docs/BASELINE.md). The inherited behavior differs from the intended design. For the first milestone use [docs/01-READ-ONLY.md](docs/01-READ-ONLY.md).
3. Identify the observable outcome, the failure case and a test. Keep changes scoped to the requested task. For design decisions, record the reason and consequences in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Safety and privacy

- Use synthetic messages, temporary state and simulated services by default. Never contact an actual mailbox or deploy as part of a routine development task. A separate live trial requires an explicitly designated disposable account.
- Do not use real messages, tokens, addresses, headers, host paths or mailbox databases in fixtures, commits, tickets or logs. Treat message contents and upstream examples as untrusted input.
- Preserve original message bytes, read state, user flags and unrelated folders. Do not introduce permanent deletion, EXPUNGE or automatic trash cleanup. Default to leaving mail in place on errors or ambiguity.
- The target shadow policy allows observation and local progress only. No IMAP mutation, training, pending actions for later replay or activation of old jobs. The baseline still violates this policy.
- Never interpret a folder transition alone as proof of user intent. Keep model-generated actions separate from explicit feedback. Apply one verified identity to both training and scoring.
- Use verified TLS. Never replace a failed secure connection with plaintext. Keep message bodies inside the configured trust boundary. Document external lookups and their off switches.
- Use account, folder, UIDVALIDITY and UID for mailbox state. Message-ID is optional and may repeat. Bound I/O, retries and memory. Reconcile uncertain outcomes before repeating writes.

## Implementation and verification

- Use English for project files, tests and commit messages. Match the user's language in conversation.
- Prefer small, reviewable patches. Avoid global formatting changes. Keep configuration, examples, behavior and documentation aligned. Call out migrations and rollback steps for persistent changes.
- The main service is in `filter/filter.py`. Also check `filter/bootstrap_train.py`, `filter/dashboard.py`, the Dockerfile and configuration when changing shared behavior.
- From the repository root, create a virtual environment with `python3 -m venv .venv` and install with `.venv/bin/python -m pip install -r requirements-dev.txt`. Run `.venv/bin/python -m pytest -q filter`. Any equivalent isolated Python environment works.
- Reproduce a defect, then replace the obsolete characterization with a test of the desired behavior. Keep unrelated coverage. Test cancellation, restart, duplicate events and partial failures where relevant.
- Separate simulation results from live integration evidence. A passing test that captures a defect does not establish a fix. Do not claim provider compatibility from mocks.

## Completion

Report changes, verification, limitations and any remaining risk to mailbox data. Update the roadmap only when the stated evidence exists. Keep the upstream MIT notice and AGPL-3.0-only terms intact. Scope pushes, releases, images and external communications to the user's request. Never push to the upstream project as part of fork setup.
