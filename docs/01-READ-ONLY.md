# First implementation task · Make shadow mode read-only

A new operator must be able to measure classification on a populated mailbox without changing its state. This is a future behavior contract. The starting revision reproduces current defects.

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
