# First implementation task · Make shadow mode read-only

A new operator must be able to measure classification on a populated mailbox without changing its state. This contract is implemented. The sections from Scope on are the original task.

## Result

| Layer | Where | Effect |
| --- | --- | --- |
| Policy | `Policy`, `Account.policy` | The mode alone decides which steps run. Shadow connects, lists folders, opens the inbox with EXAMINE, scores, idles and maintains its local database. |
| Guard | `ReadOnlyClient`, `rspamd_learn` | Anything not on the allowlist raises `ObservationViolation` before it is sent. |
| Old jobs | `Db.enter_mode` | Pending moves and learns from another or unknown mode go to `quarantined_intent` before the first connection. Nothing reads them back. |

Evidence: [observation tests](../filter/test_observation.py), [end-to-end tests](../filter/test_observation_end_to_end.py) and [CLI tests](../filter/test_bootstrap_train.py). The end-to-end tests also check the commands that the real IMAP library sends to a loopback server.

### Limits

- The guarantee covers the mailbox and training requests. Scoring still updates Rspamd's own statistics and history and causes [external lookups](02-TRUSTWORTHY-SCORES.md#external-lookups). It no longer trains any model.
- No provider and no full IMAP server were tested. That is part of M3.
- Retries are not added. Mail whose scan failed is usually not scored again once newer mail arrives. Count the `scan_failed` events. M4 adds durable retries.
- After a change to an active mode, mail that shadow never scored can be scored for the first time and then handled under the new mode. Copies in the training folders are user requests and are processed.

### Upgrade and rollback

- The first start drops pending moves and learns of every account, also in active modes. Later restarts in the same active mode keep them.
- Defaults changed: retention is 0 days instead of 10 and 7. `ssl: false` is rejected.
- The database gains two tables, `account_mode` and `quarantined_intent`. Existing tables are unchanged, so an older version can open it. It ignores the new tables, and its `shadow` writes to the mailbox again. Stop the service before a rollback. If the older version ran in between, delete the rows in `account_mode` before upgrading again, which forces a new quarantine.

## Scope

Follow the account loop and each side-effecting helper in `filter/filter.py`. Cover folder discovery, selection, scoring, move queues, Junk polling, training, cleanup, reconnects and shutdown. Check `filter/bootstrap_train.py` separately. Keep the database backward compatible or supply a reversible migration.

These functions write today. Treat the list as a starting point and search again:

| Function | Effect |
| --- | --- |
| `ensure_folders` | Creates and subscribes folders |
| `_run_account`, `select_with_uidvalidity_check` | Select folders read-write |
| `scan_inbox` | Flags mail, learns or schedules learning on a return to Inbox |
| `execute_due_moves` | Moves mail to Junk |
| `poll_junk`, `process_pending_learns` | Learn |
| `_drain_train_folder` | Learns and moves |
| `retention_sweep`, `_sweep_folder_to_trash` | Moves to Trash |
| `bootstrap_train.py` | Learns and moves |

Use two layers. The account loop decides from one policy object which steps run. Independently, the IMAP client and the learning call used in observation refuse every write and raise. The second layer catches a forgotten call site.

Do not restructure state or rewrite the scan loop here. That is M4.

| Operation | Required outcome in shadow |
| --- | --- |
| Connect and discover | Verified TLS, list folders, read-only select via EXAMINE. Missing optional folders are acceptable. |
| Read and score | Use BODY.PEEK and a local scoring endpoint. Keep flags and message bytes unchanged. Leave failures in place. |
| Next scan or restart | Persist only observation state and bounded retries. No write-capable job originates in shadow. |
| Old jobs or conflicting settings | Shadow takes precedence. Quarantine stale intent locally. Require fresh evidence before future writes. |
| Learn, create, subscribe, mark, move, clean up | No attempt. No IMAP write even if the server would reject it. No training request from the adapter. |
| Training CLI | Refuse a mutating invocation for a shadow account before login. An explicit dry run may inspect read-only. |

Scope the guarantee precisely. Scoring can still update local Rspamd statistics or trigger external modules. The Rspamd profile is corrected in [M2](02-TRUSTWORTHY-SCORES.md), so do not claim frozen model state or meaningful scores yet.

## Test sequence

1. Extend the synthetic client with a command recorder that fails on a write or read-write selection. Stub both HTTP paths. Exercise the real service loop with controlled stop conditions and time.
2. Seed old Junk, read and unread Inbox mail, a training copy, a pending learn and a due move. Include a high score, a failed scan and a missing optional folder.
3. Run two polling cycles, disconnect and resume against the same SQLite database. Compare folder inventory, subscriptions, flags, UIDs, message bytes and training calls with the initial state.
4. Switch to an active mode in the fixture. Verify that observation produced no delayed mutations and stale jobs cannot execute. Include a positive control for an intentional action in active mode.
5. Update legacy test fixtures that intentionally exercise learning to use an active mode. Convert obsolete shadow characterizations to regression tests. Retain the unrelated Issue 2 and Issue 4 reproductions.

## Done

The full suite passes, the command trace contains no forbidden operation, and documentation describes actual scope and limitations. Include the test results and changed defaults in the change summary. Keep deployment and provider integration outside this task.
