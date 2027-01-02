# Development roadmap

**Goal** — Run a small, self-hosted post-delivery spam filter on Linux for existing IMAP accounts. A user should be able to inspect decisions and correct mistakes from an ordinary mail client. Support for one provider must not shape the protocol model.

**Current state** — Development baseline. M1 and M2 are done: `shadow` is read-only, and each score belongs to its message. M3 has measured exported mail: 12% of the spam is detected without training and 28% with a small trained model, each without false alarms. The goal is 50%. Next, 30 days of read-only observation show what is detected on arrival. Everything else still behaves as described in [BASELINE.md](docs/BASELINE.md). Check off work only when its tests and documentation are in the repository.

**Order** — Work from top to bottom. M1 and M2 make observation safe and its scores meaningful. M3 then answers on real mail whether the approach is worth the remaining effort. Everything that changes a mailbox comes after that.

## M1 · Read-only observation

- [x] Enforce a single policy for startup, reconnect, processing, old pending work, periodic tasks and training tools.
- [x] Observe an inbox with no training folders using read-only selection and non-marking fetches. Disable retention by default. No automatic trash cleanup in supported operation.
- [x] Show unchanged remote state and zero learning requests across two cycles and a restart. Demonstrate that switching modes cannot replay shadow decisions.

Task and evidence: [docs/01-READ-ONLY.md](docs/01-READ-ONLY.md). Retention stays available in active modes as an explicit setting.

## M2 · Trustworthy scores

- [x] Correct the inherited Rspamd profile: no greylisting, no token expiry, no self-training, current fuzzy settings, no zero-weight blocklist rules.
- [x] Use the same Bayes identity for scan and learn, including aliases, forwarded mail and multiple accounts. Isolate accounts by default. Make sharing explicit. Resolve upstream [#2](https://github.com/marcelverdult/imap-spamfilter/issues/2) locally.
- [x] Avoid invented SMTP envelope information. Document checks that require trustworthy SMTP context. No message header may prevent scoring.
- [x] Every defect test in `integration/` is inverted and passes against the pinned Rspamd and Redis pair.

Task and evidence: [docs/02-TRUSTWORTHY-SCORES.md](docs/02-TRUSTWORTHY-SCORES.md).

## M3 · Observation pilot

- [x] Provide a read-only evaluation command: score a bounded number of messages from given IMAP folders or exported `.eml` files and report the score distribution per folder, without subjects or addresses.
- [x] Provide a minimal Compose file for this repository's own code: pinned images, no published ports, secrets outside Git and readable only by the service user.
- [ ] The operator runs both on a disposable STRATO account first. Record capabilities, folder names, delimiter, special-use flags, `Delivered-To` behavior, which `Received` header names the real sender, and proof of an unchanged mailbox. Only then may the operator choose to observe a real account.
- [x] Record for 30 days what observation sees, without subjects or addresses: both scores with and without the sending server, and where the user puts each message. Provide a review that needs no mailbox.
- [ ] Compare provider-only and gateway-assisted results on independently labeled mail. Decide whether to continue, and with which threshold. The limits are set in advance.

Task, instructions and results: [docs/03-OBSERVATION-PILOT.md](docs/03-OBSERVATION-PILOT.md).

## M4 · Mailbox state and recovery

- [ ] Key message state by account, folder, UIDVALIDITY and UID. Treat Message-ID as a hint. Supply a migration or a documented fresh start.
- [ ] Reconcile read mail, missing or duplicate Message-IDs, reconnects and invalidated UIDs. Keep durable retry work for transient failures without blocking later arrivals.
- [ ] Handle IMAP IDLE with bounded polling fallback. Explicitly filter UID ranges and limit fetches by count and bytes. Use optional extensions only after capability discovery.
- [ ] Demonstrate zero repeated full-body downloads over ten unchanged Junk polls on a synthetic 1,000-message folder. Verify no pre-existing messages acted on at first start and no lost retries after restart.

## M5 · Explicit training and reversible quarantine

- [ ] Make dedicated Train-Spam and Train-Ham folders independently usable with implicit move learning disabled. Support training on copies. Keep originals and provide a record of each outcome.
- [ ] Distinguish newly learned, already known, declined, failed, retried and moved results. Allow an opposite correction after a decline. Resolve upstream [#4](https://github.com/marcelverdult/imap-spamfilter/issues/4) locally.
- [ ] Ensure provider filtering, client rules and the gateway's own moves never train the model by default. Test multiple clients, duplicates and prompt corrections.
- [ ] Provide optional marking and optional quarantine. Make thresholds configurable, preserve user stars, and support recovery without immediate re-quarantine. Test interrupted operations and missing destination folders. Never infer that a score authorizes deletion.

## M6 · Privacy and deployment

- [ ] Minimize stored metadata and default logging. Keep verified TLS (enforced since M1). Provide disabled telemetry, explicit external lookup controls, and a documented local-only classification profile. Audit network traffic in that profile.
- [ ] Provide portable Docker Compose for Debian and other Linux hosts, including NAS systems. Pin dependencies and images, support amd64 and arm64, verify backup and restore. Avoid mutable downloads in bootstrap scripts.
- [ ] Report last successful sync, pending retries and scan failures per account. Test an outage while the process remains alive.
- [ ] Decide on the inherited dashboard and Unraid files: remove, or bring up to the rules above. Before remote UI use, implement a prominent corresponding-source offer for the deployed version.

## M7 · Release

- [ ] Repeat the pilot checks with a second IMAP implementation. Keep provider quirks in tested adapters.
- [ ] Require zero unintended mailbox changes in observation and a successful recovery exercise. Document tested versions, limitations, upgrade and rollback. Verify license material in archives and images. Use a distinct fork release name and semantic versioning.

## Later options

Optional MQTT and Home Assistant discovery with aggregate counts only, additional training routes and provider profiles. No SMTP relay, MX changes, hosted mail service or mandatory cloud dependency is planned.
