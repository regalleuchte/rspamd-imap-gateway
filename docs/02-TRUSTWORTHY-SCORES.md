# Second implementation task · Make scores trustworthy

An observation run is only useful if the recorded score is the score of that message. With the inherited profile it often was not. This task is done. It needed no mailbox and changed no IMAP behavior. The sections from Scope on are the original task.

## Result

| Area | Now | Where |
| --- | --- | --- |
| Own score per message | Greylisting is off. | `greylist.conf` |
| Learned data | Stays until removed. Learning into a full Redis is reported as an error. | `classifier-bayes.conf` |
| Model state | Scoring trains nothing. | `neural.conf` |
| External lists | Fuzzy lookup works with the key of the image. Only weighted blocklist rules run. | overrides removed |
| Identity | Scoring and training send the same `Deliver-To` request header and the original message. | `Account.identity`, `identity_header` |
| Isolation | Accounts share a model only if each of them sets the same `bayes_user`. Otherwise the service refuses to start. | `load_accounts` |
| Envelope | None is sent. No text from a message reaches a request header. | `rspamd_scan` |
| Client address | Unknown and treated as such. Checks that need it give no points. | `options.inc`, `hfilter.conf`, `*_group.conf` |

Evidence: [integration tests](../integration/test_rspamd_baseline.py) against Rspamd 4.3.4 and Redis 8.8.6, and [identity tests](../filter/test_identity.py). No `_defect` test is left in `integration/`. Undoing any one of the fixes makes at least one test fail.

### Before and after

The same harmless message in different situations, without DNS. The default threshold is 8.

| Situation | Before | After | Cause of the difference |
| --- | --- | --- | --- |
| No `Received` header | 3.8 | 1.0 | unknown host name 2.5, sender called forged 0.3 |
| One hop, from the sender | 1.2 | 1.0 | sender called forged |
| Provider-internal hop on top | 5.8 | 1.0 | unknown host name 2.5, no reverse DNS 2 |
| Sent to an alias or list | 0 (greylisted), then 3.2 | 1.0 | recipient called forged 2 |
| Login is not an address | 8.9 | 1.0 | headers called broken 8 |
| Read receipt requested | 0 (greylisted), then 4.2 | 1.0 | receipt address called forged 2 |

"Then" is the score with greylisting off and the other defects still present. The remaining 1.0 is mostly `DATE_IN_PAST`, because the sample is older than a day.

### Checks without SMTP context

| Check | State |
| --- | --- |
| SPF, reverse DNS, HELO and host name, blocklists for the client address | Do not run. |
| DMARC failure, including the list of well-known domains | Shown with 0 points. DMARC passes with SPF or DKIM, and only DKIM can be checked. |
| Forged sender or recipient | Do not run. |
| Read receipt address | Shown with 0 points. |
| DKIM, DMARC success by signature, content, links, Bayes, fuzzy, blocklists for addresses in `Received` headers | Work as usual. |

With `provider_domains` the first group except HELO and host name patterns also runs, see [observation](03-OBSERVATION-PILOT.md#run-3--real-account). This applies to observation and to `evaluate files --provider-domain`, not to `flag` and `move`.

### External lookups

| Lookup | Sent | Off switch in `rspamd/local.d/` |
| --- | --- | --- |
| Fuzzy storage of rspamd.com, UDP 11335 | Hashes of text and attachments, no plain text | `fuzzy_check.conf` with `enabled = false;` |
| DNS blocklists: Spamhaus, SURBL, URIBL, MSBL, DNSWL, Spameatingmonkey, blocklist.de, rspamd.com and others | Domains and IP addresses from links, senders and `Received` headers. Mail addresses as hashes. | `rbl.conf` with `enabled = false;` |
| DNS records for DKIM and DMARC | Domain of the sender or signer | `dkim.conf`, `dmarc.conf` |
| Rule lists from maps.rspamd.com and sa-update.surbl.org, HTTP(S) | Nothing from messages. The host's IP address is visible. | None tested. Block outgoing traffic. |

The first two switches were tried and stop the lookups. A complete local-only profile is part of M6.

### Limits

- Detection quality is unknown. These tests show that the score belongs to the message, not that it is right.
- No external service was contacted. DNS answers for DKIM and DMARC are simulated.
- Scores are lower than before, so an existing threshold catches less. M3 decides on the threshold.
- `DATE_IN_PAST` adds 1 point to mail scored more than a day after it was sent. The evaluation command in M3 must account for that.
- Learned data grows without limit. In a synthetic run with 300 words per message it took about 45 KiB per message, so 1 GiB holds roughly 23,000. Beyond `maxmemory` with `noeviction` training fails and scoring continues.
- Rspamd keeps its last 200 results in Redis, including subjects and addresses. This is unchanged and belongs to M6.

### Upgrade and rollback

- Delete `fuzzy_check.conf` and `rbl.conf` from a deployed `local.d`. Copying the new files over the old ones is not enough.
- Copy the new files and restart Rspamd before the service.
- Training is kept as long as `user` and `bayes_user` stay the same. A changed identity starts with an empty model. Tokens that already expired are gone.
- Accounts with the same login at different providers used to share a model. Set a different `bayes_user` for one of them. That account starts with an empty model.
- A login or `bayes_user` with angle brackets, control characters or surrounding whitespace is rejected.
- Scores already stored in SQLite are not recalculated.
- Before a rollback, back up Redis. The old profile deletes most learned tokens within minutes.

## Scope

`rspamd/local.d/`, `rspamd_scan()`, `rspamd_learn()` and `first_recipient()` in `filter/filter.py`, and the callers in `filter/bootstrap_train.py`. Start the [integration environment](../integration/compose.yml) and confirm that its seven tests pass before the first change.

| Defect | Required outcome | Direction |
| --- | --- | --- |
| Greylisting returns zero for mail after a suspicious message | Each message gets its own score | `greylist.conf` with `enabled = false;`. The gateway cannot defer delivery, so greylisting has no purpose here. |
| Learned tokens disappear within minutes | Learned data stays until it is removed on purpose | `expire = -1;`. Record the effect on Redis size and the behavior at `maxmemory`. |
| Fuzzy key rejected by Rspamd | Fuzzy lookups work or are explicitly off | Remove the override and use the defaults of the pinned image. Document the lookup and its off switch. |
| Custom blocklist rules have zero weight | No lookup without an effect | Remove `rbl.conf`. The image already ships weighted Spamhaus rules. |
| Neural module trains itself | Observation does not change model state | Disable `neural.conf` by default. |
| A `Delivered-To` header in the message redirects the Bayes lookup | Scan and learn use the configured identity | Send the identity as `Deliver-To` request header in both paths. Stop prepending a header to the message. |
| The recipient is passed as envelope sender | No invented envelope data | Omit `From` unless a trusted value exists. Compare symbols before and after. |
| Non-ASCII recipient text prevents scoring | Every readable message is scored | Never copy message text into request headers unchecked. |

The first three configuration changes were tried on 2026-12-28. Exactly their three tests flipped and the other four kept passing. `Deliver-To` selected the identity in both scan and learn requests with Rspamd 4.3.4.

## Compatibility

Earlier training under the prepended header uses the same Redis key format, so it stays readable when the identity string is unchanged. Verify this with a test. A changed identity starts with an empty model. State that in the change summary.

## Done

Every `_defect` test in `integration/` is inverted, renamed and passes. Two accounts stay isolated and an explicit shared identity works. The unit test for issue #2 asserts the new request inputs. [BASELINE.md](BASELINE.md) stays unchanged as a historical record.
