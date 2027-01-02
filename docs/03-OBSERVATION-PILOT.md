# Third implementation task · Observation pilot

The pilot measures on real mail whether the approach is worth the remaining milestones, and with which threshold. It reads and scores. It never trains, moves or marks anything.

The tools are ready and tested with synthetic mail. The runs below belong to the operator. Results are recorded at the end of this document.

## What runs

[compose.yml](../compose.yml) starts this repository's own code. No port is published and no image is a moving target.

| Service | Purpose | Can reach |
| --- | --- | --- |
| `rspamd`, `redis`, `unbound` | Scoring, started with `up` | Rspamd: internet. Redis: Rspamd only. |
| `evaluate` | Scores exported `.eml` files. Sees no credentials. | Rspamd only |
| `account` | Scores or inspects IMAP folders once | IMAP server, Rspamd |
| `gateway` | Watches the inbox in `shadow` mode | IMAP server, Rspamd |

Accounts in `flag` or `move` mode are refused. The controller of Rspamd is off. Rspamd stores no history and logs errors only, because both would contain subjects, addresses or link domains.

## Prepare

1. Install Docker with Compose. Linux and macOS, amd64 and arm64.
2. Build and start the scoring services:

   ```sh
   docker compose --profile '*' build
   docker compose up -d --wait
   ```

   Repeat both after every update of the repository. Without the profile option the first command leaves out `evaluate`, `account` and `gateway`, which would then keep running old code.

Settings are optional and listed in [.env.example](../.env.example).

**DNS.** By default `unbound` asks the resolver of the host. Many blocklists refuse large public resolvers. The report then names the refused lists. If the network allows outgoing DNS to any server, set `DNS_MODE=recursive`. It gives more complete scores: on the same amd64 host all five tested DNS lists answered in this mode, while URIBL and DNSWL refused the resolver of the host. If `unbound` becomes unhealthy in this mode, the network blocks it.

## Run 1 · Exported mail

1. Export a single message as `.eml` first and check that it is scored.
2. Sort exported mail into folders outside this repository. Use the same names, so that the report stays readable:

   | Folder | Content |
   | --- | --- |
   | `ham` | At least 500 wanted messages: personal mail, subscribed newsletters, mailing lists, invoices, orders, parcel notices, password resets. Also wanted mail that the provider took for spam. |
   | `spam-caught` | Spam and phishing that the provider itself put into its spam folder |
   | `spam-missed` | Spam and phishing that arrived in the inbox, even if it was moved or deleted by hand later |

   If nobody knows which spam the provider caught, use one folder `spam`. The comparison with the provider is then not possible.

   - Each message belongs in one folder only. Judge it by whether it was wanted, not by how it looks.
   - Take `ham` from the whole mix and mostly from the last twelve months. A selection of harmless messages hides false alarms.
   - Leave out sent mail, drafts and messages that nobody can classify.
3. Score them. The folder is mounted read-only:

   ```sh
   MAIL_DIR=~/mail-export docker compose run --rm evaluate --limit 1000 ham spam-caught spam-missed
   ```

On Linux the container reads the files as user 99 and group 100. Group 100 is `users` on Debian. If the report counts every message as failed, the files are probably private to their owner. If they belong to group 100, `chmod -R g+rX FOLDER` is enough. Use a folder that other people cannot open, and delete it after the evaluation.

## Run 2 · Disposable account

1. Copy [accounts.yml.example](../accounts.yml.example) to `secrets/accounts.yml` and enter the account. Only user 99 may read the file. Group 100 gets no access, because on Debian it contains ordinary users:

   ```sh
   mkdir -p -m 700 secrets
   cp accounts.yml.example secrets/accounts.yml
   # edit secrets/accounts.yml, then on Linux:
   sudo chown 99:0 secrets/accounts.yml
   chmod 400 secrets/accounts.yml      # on Linux with sudo
   ```

2. Send a few harmless messages to the account from another provider. Leave some unread.
3. Take the inventory. `--provider-domain` is the domain of the server named after `by` in the first `Received` line of a message:

   ```sh
   docker compose run --rm account inspect NAME --show-names --provider-domain DOMAIN
   ```

4. Start observing and wait a few minutes. The second command counts what happened, `scan` stands for a scored message:

   ```sh
   docker compose --profile observe up -d
   docker compose exec gateway python -c "import sqlite3; print(*sqlite3.connect('/state/spamfilter.db').execute('SELECT event, COUNT(*) FROM events GROUP BY event'), sep='\n')"
   ```

   Mail that was there before the start is not scored.

5. Repeat the inventory. Without new mail every fingerprint must be the same.
6. Send another message, wait until `scan` has gone up by one, and check in a mail client that it is still unread in the inbox.
7. Score the inbox: `docker compose run --rm account account NAME INBOX`

## Run 3 · Real account

Only after run 2 went well, and only if the operator wants to. Use the same commands. Leave out `--show-names` if the output will be shared.

## Learning trial

Run 1 measures Rspamd without training. If the result is below the limits, the learning trial shows whether training would change that. It uses the same exported mail and touches no mailbox. At least 30 messages per class must be left to learn from, so 60 spam messages are the minimum.

```sh
docker compose run --rm trial --provider-flag HEADER ham spam
docker compose --profile trial rm -sf trial-rspamd trial-redis
```

`HEADER` is the header in which the provider marks spam with `YES`. Leave the option out if there is none.

- A separate Rspamd learns a part of the messages and judges the others. It has no internet access. What it learned is kept in memory only and is gone after the second command. The Rspamd of the pilot supplies the score without training and learns nothing.
- **By time:** the older half teaches, the newer half is judged. Age comes from the newest `Received` header, because the sender controls `Date`.
- **In turns:** four fifths teach, the last fifth is judged, five times. Each message is judged once. Similar messages of one wave can be on both sides, so this result can be too good.
- **The worse of both results counts**, with the lowest threshold that allows at most 1 false alarm in 500.
- **Control:** the same with meaningless labels. If that detects much more spam than no training, the measurement is void.
- The score after training is the score without training plus the points of `BAYES_SPAM` or `BAYES_HAM` with the default weights.
- Nothing is reported if a message could not be scored or too little was learned.

| Result that counts | Consequence |
| --- | --- |
| At least 50% | Continue, with training earlier in the roadmap |
| 20% to 50% | Collect 200 spam messages and repeat |
| Below 20% | Recommend to end the project |

These limits were set before the first run.

## Read the report

- **Threshold table.** In `ham` every hit is a false alarm. In the spam folders every hit is a detection.
- **DATE_IN_PAST** is left out of all scores, because old mail would get a point that it did not have on arrival.
- **Refused or failed lookups** mean that scores are too low.
- **R_DKIM_REJECT** in most messages means that the export changed them.
- `--outliers 5` also lists date, score and symbols of the lowest and highest scores. Use it to find a message in the mail client.
- At most 1,000 messages per folder are scored, 200 by default. IMAP folders supply the newest, file folders a fixed random sample. Messages above 5 MiB are skipped and counted.
- Exit code 0 means complete, 1 that something was not scored, 2 wrong usage and 3 that the run stopped. Only the type of an error is shown. `gaierror` stands for an unknown host name, `LoginError` for a rejected login.

The output contains no subjects, addresses or file names. Folder names appear as typed.

## Decide

These limits were set before the first measurement.

| Result | Consequence |
| --- | --- |
| A threshold with at most 1 false alarm in 500 wanted messages detects at least 50% of the missed spam | Continue with M4 |
| Same limit, 20% to 50% | Collect spam first and measure with a trained model |
| Same limit, below 20% | Reconsider the project |

With a single `spam` folder the share of all spam counts.

## Limits

- **Small sample.** With 100 spam messages the detection rate is accurate to about 10 percentage points. No false alarm in 500 messages means a true rate below 0.6% with 95% confidence.
- **Time.** Blocklists know today's spam. Links in old messages may be listed by now or no longer. Fresh mail can score differently.
- **No training and no client address.** Bayes needs 200 learned messages per class. SPF and blocklists for the sender's server do not run, see [M2](02-TRUSTWORTHY-SCORES.md#checks-without-smtp-context). The pilot shows a lower bound.
- **Transferred data.** The [external lookups](02-TRUSTWORTHY-SCORES.md#external-lookups) also apply to exported mail. They reveal hashes, domains and IP addresses to others.
- **Stored data.** `gateway` keeps sender, subject and score of observed mail in the volume `state`. Its log names the message ID of failed scans and also the subject of suspicious mail, so do not share it unchecked. `evaluate` and `account` store nothing.

## Stop and remove

```sh
docker compose --profile observe stop gateway   # stop observing
docker compose --profile '*' down -v            # remove everything including the database
```

Delete the exported mail and `secrets/accounts.yml` if they are no longer needed. There is nothing to undo in the mailbox.

## Tests

`python -m pytest -q deploy` starts the services as a separate project and checks the table above, DNS after a replaced resolver, and that a marker in a message appears in no log, volume or Redis key. It needs internet access. [Evaluation](../filter/test_evaluate.py) and [inventory](../filter/test_inspect.py) have unit tests, including the commands on the wire.

## Results

Measured on 2027-01-02 with Rspamd 4.3.4, Redis 8.8.6 and `DNS_MODE=recursive` on amd64. The mail came from one mailbox: 1,045 wanted messages and 85 spam messages, exported with two programs. In a sample of 11 messages both had left the content unchanged. Most of the spam had been sorted by hand, so nearly all of it counts as missed by the provider.

**Run 1, without training.** 1,000 wanted messages were sampled. The first threshold within the limit is 9.

| Threshold | False alarms in 1,000 ham | Detected of 85 spam |
| --- | --- | --- |
| 6 | 21 (2.1%) | 16 (18.8%) |
| 8 | 8 (0.8%) | 13 (15.3%) |
| 9 | 0 | 10 (11.8%) |

The provider had marked 8 of the 85 spam messages and none of the wanted ones with `X-GEM-Spam-Flag: YES`. Run 1 is below the limit of 20%.

**Learning trial.** One run, no message left out. Best threshold 6, without a false alarm.

| | Untrained | Trained | Spam tested | Ham tested |
| --- | --- | --- | --- | --- |
| By time, 42 spam learned | 14.0% | 27.9% | 43 | 523 |
| In turns, about 67 spam learned | 11.8% | 28.2% | 85 | 1,045 |
| Control with meaningless labels | 14.0% | 20.9% | 43 | 523 |

- **Result that counts: 27.9%.** By the limits set in advance: collect 200 spam messages and repeat.
- With 95% confidence the true rate is between 17% and 43% by time, and between 20% and 39% in turns. 50% is not reached in either case.
- The control stayed within its margin, but detected 3 messages more than no training. So a part of the gain is not knowledge about spam.
- More spam to learn from made no visible difference between the two methods. They differ in more than that, so this is only a hint.
- Together, the provider's mark and the trained filter cover 15 of 43 and 31 of 85 spam messages, about 35%.

Run 2 has not taken place.

| Question about the provider | Answer |
| --- | --- |
| Capabilities, delimiter, special-use flags | |
| Name of the spam folder | |
| `Delivered-To` compared with the login | |
| `Received` header that names the real sender | |
| Fingerprints before and after observation | |
