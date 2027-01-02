# Architecture and decisions

## System boundary

The provider accepts SMTP and stores the original message. Mail clients and this gateway share the IMAP view. IMAP IDLE can signal changes while connected. Polling and reconciliation cover interruptions. The gateway has no opportunity to reject mail during SMTP delivery. Clients may see new mail before classification.

| Component | Responsibility | Persistent data |
| --- | --- | --- |
| Provider | Holds originals, folders and flags | Mailbox |
| Python adapter | Discovers work, obtains scores, applies local policy | SQLite progress and action records |
| Rspamd | Scores message copies, processes requested feedback | Redis statistics and classifier state |
| Optional dashboard | Shows service health and outcomes | Reads existing service state |

The upstream stack includes a recursive DNS resolver. Requests to external DNS and fuzzy services can disclose information derived from mail even when Rspamd runs locally. The deployment design must document and control these paths. A local resolver alone does not ensure offline operation.

## Target decisions

### Preserve evidence and user intent

Use a non-marking fetch. Send the original message bytes only to a trusted local scanner. Keep transport context separate from message data. Do not invent envelope fields or treat arbitrary Received and Authentication-Results headers as provider assertions. Trust requires a documented provider boundary.

A message location is identified by account, folder, UIDVALIDITY and UID. A move can change that identity. Use confirmed destination mapping where available. Treat Message-ID and content fingerprints as correlation hints, especially with copies. Reconcile ambiguous outcomes without acting on another message.

### Separate observation, action and feedback

1. Record the observed UID and scan outcome. Retry transient errors independently of the discovery cursor.
2. Evaluate policy. In observation mode the decision ends here. In active modes recheck identity, flags, folder and policy before any change.
3. For an authorized move, record intent and reconcile the destination before recording success. On reconnect, invalidate unsafe pending work. No permanent deletion or copy-and-expunge fallback.
4. A dedicated training queue captures a deliberate request. The gateway must not learn from its own verdict or a provider's Junk placement. Distinguish processing a copy from changing Bayes statistics. Never remove the original as part of training.

### Minimize access

Treat IMAP credentials, SQLite, Redis, logs and backups as sensitive. Keep secrets outside the repository. Default to counts, outcome categories and timestamps. Do not store full messages for retries when they can be fetched safely again. Keep management interfaces private. Identify every component that can transfer data off-host.

## Integration evidence still needed

An isolated IMAP service must validate UID handling, flags and reconnect behavior. A real Rspamd and Redis pair must validate identity selection, declined learning and model isolation. A provider pilot must separately verify capabilities and delivery headers. Use synthetic mail throughout. Record component versions, sample size, error counts and observed differences.

## Decision log

Add new entries at the end. State the reason and what it costs.

| Date | Decision | Reason and consequence |
| --- | --- | --- |
| 2026-12-28 | Extend the inherited service step by step instead of rewriting it | The defects are localized and now covered by tests. Message state is the exception and is replaced in M4. |
| 2026-12-28 | Only dedicated training folders train | Mail clients and provider filters also move mail to Junk, and a move carries no author. Users need one extra folder instead of the Junk button. |
| 2026-12-28 | Pilot in observation before state and training work | Real scores decide whether the remaining milestones are worth it. The pilot accepts known gaps such as unscored mail without Message-ID. |
| 2026-12-28 | Pass identity as a `Deliver-To` request header | Verified with Rspamd 4.3.4 for scan and learn. Keeps message bytes original. Recheck when changing the Rspamd version. |
| 2026-12-28 | License the fork under AGPL-3.0-only | Modified versions offered over a network must publish their source. Upstream code keeps its MIT terms. Changing the license later needs the consent of every contributor. |
| 2026-12-28 | One `Policy` derived from the mode, plus a client and a learning call that refuse on their own | A forgotten check must fail before anything is sent. The guard is an allowlist, so new steps need a deliberate entry. A violation stops the cycle and waits for the longest backoff. |
| 2026-12-28 | Quarantine stored jobs on every mode change and at every start in `shadow` | A job is only valid under the mode that created it. Pending jobs are dropped once on the first start after the upgrade, in active modes too. |
| 2026-12-28 | Observation reads the inbox only | The Junk poll served learning from moves. Junk is not scored until the evaluation command in M3. |
| 2026-12-28 | Reject `ssl: false` in every mode | The password would cross the network in plaintext. Moved forward from M6. Servers without implicit TLS are not supported. |
| 2026-12-28 | Retention off by default, explicit opt-in in active modes | A copy keeps its old date and can be swept at once, and providers empty Trash. Removing the feature is left open. |
| 2026-12-29 | Send no SMTP envelope, only the identity | Login and `To` header are not the envelope. As substitutes they cost regular mail up to 8 points. Checks for forged senders and recipients no longer run. |
| 2026-12-29 | Ignore the client address in `Received` headers until M3 | The top header can name a server inside the provider. Costs SPF and blocklists for the client address. DMARC failures give no points, because they cannot be told from a missing SPF result. |
| 2026-12-29 | Refuse to start if accounts would share a Bayes model by accident | The same login at two providers mixed two mailboxes. Sharing needs the same `bayes_user` on every account involved. |
| 2026-12-29 | Keep the fuzzy lookup of the image switched on | It recognizes known bulk mail before Bayes is trained. Hashes of message parts go to rspamd.com. The off switch is documented, a local-only profile follows in M6. |
| 2026-12-29 | Keep learned tokens without expiry | Feedback is rare and explicit. Redis grows with every trained message and refuses new training at its memory limit. |
| 2027-01-01 | Evaluate exported `.eml` files as well as IMAP folders | The disposable account holds no real mail. Files need no credentials and cannot endanger a mailbox. Their export may have changed them. |
| 2027-01-01 | Run exported mail in a container that reaches only Rspamd | Untrusted files meet no credentials and no way out. Costs a second service definition. |
| 2027-01-01 | Switch off history, controller and detailed logs of Rspamd in the pilot | They would store subjects, addresses and link domains. Moved forward from M6. Troubleshooting needs a temporary change of the log level. |
| 2027-01-01 | Ask the host's resolver by default, resolve recursively on request | Some networks block all other DNS servers. Blocklists may refuse the host's resolver, which the evaluation reports. |
| 2027-01-01 | Give the resolver a fixed internal address | Rspamd resolves its name once at start and kept asking the old address. The small subnet can be changed. |
| 2027-01-02 | Refuse scan requests that name a file | Rspamd allows them by default, so any client of the scan port could have files of its container read. The service always sends the message itself. |
| 2027-01-02 | Measure training on exported mail before building it | Without training the pilot missed its limit. A separate Rspamd learns in memory and without internet access, so neither the pilot nor a mailbox is affected. Needs 30 instead of 200 messages per class, which makes the result a hint. |
| 2027-01-02 | Use the address of the sending server, but only from the line the provider wrote | Enables SPF and blocklists for senders. Anything unclear switches it off for that message, because lower lines can be forged. Needs `provider_domains` per account. |
| 2027-01-02 | Observe a real mailbox for 30 days with both variants | Exported mail cannot show what blocklists say on arrival. Costs twice the scans. The limits for the result were set before. |
| 2027-01-02 | Observation also reads the spam folder and keeps its own table | Replaces "Observation reads the inbox only". Where the user puts a message is the label for the review. It is never used to train. A digest of the header is the key, so nothing in the table names a person, and duplicate or missing Message-IDs do no harm. |
| 2027-01-02 | An active mode does not act on mail that observation has seen | The search for new mail can return the last message again. |

Known deviation: `flag` and `move` still learn from moves between Inbox and Junk, against the decision above. `learn_from_moves` also controls the training folders. Both are separated in M5.

Open questions for the maintainer: keep or remove the inherited dashboard and Unraid files (M6).
