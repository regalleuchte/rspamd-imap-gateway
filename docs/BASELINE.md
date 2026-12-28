# Baseline at upstream 74e5955

Findings from the [upstream source](https://github.com/marcelverdult/imap-spamfilter/tree/74e5955cb6e4c5ede8279baca88bddc5e2c02f65) and local synthetic tests on 2026-12-28. This is a historical record. Follow the [roadmap](../ROADMAP.md) for current progress.

## Evidence

[Fourteen characterization tests](../filter/test_imap_baseline.py) exercise the original service code with temporary SQLite state, a small IMAP model and stubbed Rspamd HTTP responses. The eleven [original tests](../filter/test_learn.py) focus on the learning path. These tests establish control flow. They cannot measure detection accuracy, TLS behavior on a provider, server-specific flags or actual Redis classification results.

| Observation | Evidence and consequence |
| --- | --- |
| Shadow can move mail | The account loop runs training and retention outside the scoring mode check. An old Junk item moved to Trash even with learning off. A training copy also moved. Zero retention disabled both sweeps in isolation. Folder creation still follows startup discovery. |
| Age can precede training | The sweep uses IMAP BEFORE and the internal message date. A copy can keep its old date and immediately qualify for cleanup. |
| Feedback can be ambiguous | Direct delivery to Junk did not teach spam. A recorded move by the service was excluded. An external move after an Inbox observation triggered learning regardless of actor. A return could teach ham. Disabling move learning disabled the training folders too. |
| A declined request can suppress correction | After a simulated HTTP 204, a subsequent opposite training copy moved without a new HTTP request. The shared unlearnable status can suppress attempts for up to 30 days. See [upstream #4](https://github.com/marcelverdult/imap-spamfilter/issues/4). |
| Training and scoring supply different identities | Training prepends Delivered-To to the copy and scanning supplies Rcpt. A conflicting delivery header can take priority. The scanner also passes a recipient as envelope sender. The test verifies request inputs. The classifier effect is confirmed below. See [upstream #2](https://github.com/marcelverdult/imap-spamfilter/issues/2) and [Rspamd 4.3.4](https://github.com/rspamd/rspamd/blob/4.3.4/src/libserver/task.c#L1615-L1653). |
| New mail can escape scanning | Already-read mail and mail without a Message-ID were skipped. A failed scan was left behind the high-water mark after a second message arrived. |
| A repeated Message-ID is taken for a user correction | State is keyed by Message-ID. After Junk was emptied, a second copy of a known spam stayed in the Inbox and was learned as ham. |
| The last existing UID can be revisited | A query for n:* can include the highest UID even if n exceeds it. The model implements [RFC 3501 §6.4.8](https://www.rfc-editor.org/rfc/rfc3501.html#section-6.4.8). |
| Unchanged Junk mail is repeatedly fetched | Two polls of one unchanged message caused two body downloads. This includes attachments. The baseline uses a default interval of 120 seconds. |

## Evidence with a real Rspamd

[Seven integration tests](../integration/test_rspamd_baseline.py) use the inherited profile with Rspamd 4.3.4 and Redis 8.8.6, synthetic mail and no DNS. Blocklists and provider behavior are not covered.

| Observation | Evidence and consequence |
| --- | --- |
| Greylisting suppresses scores | The gateway derives the envelope from recipient data and passes no client address, so all mail addressed to the same recipient shares one greylist key. After one message scored above 4, the next three equally suspicious messages scored 0. With separate envelopes each was scored. The default window is five minutes. |
| Learned Bayes data is deleted | `expire = 0` sets a zero-second lifetime. More than half of the learned tokens were gone within a minute. A longer manual run went from about 1,380 tokens to 9 in three cleanup cycles. |
| Issue 2 reproduced | With a trained identity, a message without `Delivered-To` received BAYES_SPAM. The same kind of message with a foreign `Delivered-To` did not. The `Deliver-To` request header restored it. |
| Fuzzy lookup inactive | Rspamd rejects the inherited encryption key at startup. |
| Blocklist overrides without effect | The three custom rules in `rbl.conf` have weight 0. They cause lookups but no score. |
| Some mail is never scored | A non-ASCII recipient makes the HTTP request fail locally. |

A manual run on 2026-12-25 with a Dovecot server and the unmodified container confirmed several unit findings end to end: old Junk moved to Trash in shadow, mail that arrived during an Rspamd outage was not rescored, and a repeated Message-ID was learned as ham after Junk had been emptied.

## Other code observations

- The TLS-enabled path creates a default SSL context. The inherited plain connection path calls login without STARTTLS. Use only verified implicit TLS in development designs.
- Message metadata in SQLite and logs can identify correspondents. Revisit collection, storage lifetime and backups before any provider pilot.
- The process heartbeat does not prove a successful mailbox sync. Track progress separately per account.
- The inherited installer makes `accounts.yml` readable for group 100. On Debian-based systems that is `users`, which can include every normal account.
- `MAX_FETCH_BYTES` is defined but never applied. Message size is unbounded.
- The original deployment scripts target upstream images and mutable configuration. Consult the [historical README](https://github.com/marcelverdult/imap-spamfilter/blob/74e5955cb6e4c5ede8279baca88bddc5e2c02f65/README.md) only to understand inherited behavior.

## Other upstream discussions

[Multiple Ham routes](https://github.com/marcelverdult/imap-spamfilter/issues/1), [MQTT monitoring](https://github.com/marcelverdult/imap-spamfilter/issues/3) and [tiered handling](https://github.com/marcelverdult/imap-spamfilter/issues/5) are design input. No third-party issue attachment was merged into this baseline.
