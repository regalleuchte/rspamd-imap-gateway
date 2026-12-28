# Second implementation task · Make scores trustworthy

An observation run is only useful if the recorded score is the score of that message. With the inherited profile it often is not. This task needs no mailbox and changes no IMAP behavior.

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
