# Development roadmap

**Goal** — Run a small, self-hosted post-delivery spam filter on Linux for existing IMAP accounts. A user should be able to inspect decisions and correct mistakes from an ordinary mail client. Support for one provider must not shape the protocol model.

**Current state** — Development baseline. The inherited service still behaves as described in [BASELINE.md](docs/BASELINE.md). All milestones below are open. Check off work only when its tests and documentation are in the repository.

## M1 · Read-only observation

- [ ] Enforce a single policy for startup, reconnect, processing, old pending work, periodic tasks and training tools.
- [ ] Observe an inbox with no training folders using read-only selection and non-marking fetches. Disable retention by default. No automatic trash cleanup in supported operation.
- [ ] Show unchanged remote state and zero learning requests across two cycles and a restart. Demonstrate that switching modes cannot replay shadow decisions.

Start with [the first implementation task](docs/01-READ-ONLY.md). Observation is a prerequisite for a live trial.

## M2 · Correct classification and feedback

- [ ] Use the same Bayes identity for scan and learn, including aliases, forwarded mail and multiple accounts. Isolate accounts by default. Make sharing explicit.
- [ ] Distinguish newly learned, already known, declined, failed, retried and moved results in the service, CLI and metrics. Allow an opposite correction after a decline. Resolve upstream [#2](https://github.com/marcelverdult/imap-spamfilter/issues/2) and [#4](https://github.com/marcelverdult/imap-spamfilter/issues/4) locally.
- [ ] Test against a pinned Rspamd and Redis pair using synthetic messages. Verify per-identity Bayes symbols on held-out examples and confirm that a second account remains isolated. Record versions and effective learning thresholds.
- [ ] Avoid invented SMTP envelope information. Compare scans with missing and conflicting transport headers. Document checks that require trustworthy SMTP context.

## M3 · Explicit training and reversible quarantine

- [ ] Make dedicated Train-Spam and Train-Ham folders independently usable with implicit move learning disabled. Support training on copies. Keep originals and provide a record of each outcome.
- [ ] Ensure provider filtering, client rules and the gateway's own moves never train the model by default. Test multiple clients, duplicates and prompt corrections.
- [ ] Provide observation, optional marking and optional quarantine. Make thresholds configurable, preserve user stars, and support recovery without immediate re-quarantine. Test interrupted operations and missing destination folders. Never infer that a score authorizes deletion.

## M4 · Incremental sync and recovery

- [ ] Handle IMAP IDLE with bounded polling fallback. Track UIDVALIDITY per folder, explicitly filter UID ranges, and limit fetches by count and bytes. Use optional extensions only after capability discovery.
- [ ] Reconcile read mail, missing or duplicate Message-IDs, reconnects and invalidated UIDs. Keep durable retry work for transient failures without blocking later arrivals.
- [ ] Demonstrate zero repeated full-body downloads over ten unchanged Junk polls on a synthetic 1,000-message folder. Verify no pre-existing messages acted on at first start and no lost retries after restart.

## M5 · Privacy and deployment

- [ ] Minimize stored metadata and default logging. Provide verified TLS, secrets outside Git, disabled telemetry, explicit external lookup controls, and a documented local-only classification profile. Audit network traffic in that profile.
- [ ] Provide portable Docker Compose for Debian and other Linux hosts. Pin dependencies and images, support amd64 and arm64, keep management endpoints private and verify backup and restore. Avoid mutable downloads in bootstrap scripts.
- [ ] Report last successful sync, pending retries and scan failures per account. Test an outage while the process remains alive.
- [ ] Before remote UI use, implement a prominent corresponding-source offer for the deployed version. Verify license material and build instructions in release archives and images.

## M6 · Provider pilot and release

- [ ] Test a disposable STRATO account first. Verify advertised capabilities, folder names, delimiter, TLS, flags, reconnect and UID behavior. Repeat with a second implementation. Keep provider quirks in tested adapters.
- [ ] Compare provider-only and gateway-assisted outcomes on independently labeled mail. Report false positives, missed spam, latency, traffic and sample sizes separately. Do not train on the evaluation set.
- [ ] Require zero unintended mailbox changes in observation and a successful recovery exercise before enabling quarantine. Document tested versions, limitations, upgrade and rollback. Use a distinct fork release name and semantic versioning.

## Later options

Optional MQTT and Home Assistant discovery with aggregate counts only, additional training routes and provider profiles. No SMTP relay, MX changes, hosted mail service or mandatory cloud AI dependency is planned.
