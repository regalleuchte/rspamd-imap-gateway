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
| `gateway` | Watches inbox and spam folder in `shadow` mode | IMAP server, Rspamd |
| `review` | Shows what `gateway` recorded | Nothing |

Accounts in `flag` or `move` mode are refused. The controller of Rspamd is off. Rspamd stores no history and logs errors only, because both would contain subjects, addresses or link domains.

## Prepare

1. Install Docker with Compose. Linux and macOS, amd64 and arm64.
2. Build and start the scoring services:

   ```sh
   docker compose --profile '*' build
   docker compose up -d --wait
   ```

   Repeat both after every update of the repository. Without the profile option the first command leaves out `evaluate`, `account`, `gateway` and `review`, which would then keep running old code.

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

   With `--provider-domain DOMAIN` after `evaluate` every message is scored twice, without and with the address of the server that sent it. `DOMAIN` is explained in run 2. Both variants stand side by side.

On Linux the container reads the files as user 99 and group 100. Group 100 is `users` on Debian. If the report counts every message as failed, the files are probably private to their owner. If they belong to group 100, `chmod -R g+rX FOLDER` is enough. Use a folder that other people cannot open, and delete it after the evaluation.

## Run 2 · Disposable account

1. Copy [accounts.yml.example](../accounts.yml.example) to `secrets/accounts.yml` and enter the account. Set `provider_domains` to the domain of the server named after `by` in the first `Received` line of a message. Only user 99 may read the file. Group 100 gets no access, because on Debian it contains ordinary users:

   ```sh
   mkdir -p -m 700 secrets
   cp accounts.yml.example secrets/accounts.yml
   # edit secrets/accounts.yml, then on Linux:
   sudo chown 99:0 secrets/accounts.yml
   chmod 400 secrets/accounts.yml      # on Linux with sudo
   ```

2. Send a few harmless messages to the account from another provider. Leave some unread.
3. Take the inventory. `DOMAIN` is the same as in `provider_domains`:

   ```sh
   docker compose run --rm account inspect NAME --show-names --provider-domain DOMAIN
   ```

4. Start observing and wait a few minutes. The line `Recorded so far` of the second command counts messages and scores:

   ```sh
   docker compose --profile observe up -d
   docker compose run --rm review NAME
   ```

   Mail that was there before the start is not scored.

5. Repeat the inventory. Without new mail every fingerprint must be the same.
6. Send two messages and wait until both are recorded and scored. Check in a mail client that they are still unread in the inbox.
7. Move one of them to the spam folder. After two minutes `in the spam folder` must have gone up by one. Move it back, and the number must go down again.
8. Score the inbox: `docker compose run --rm account account NAME INBOX`

## Run 3 · Real account

Only after run 2 went well, and only if the operator wants to. Use the same commands. Leave out `--show-names` if the output will be shared. The observation takes 30 days.

**What the operator does meanwhile:** always move spam to the spam folder on the server, never delete it directly. Spam that is deleted counts as wanted mail and spoils the result. Take wanted mail out of the spam folder.

**What the service does:** it scores each new message once without and once with the address of the sending server, whether it was read already or not. It looks at the spam folder every two minutes at the latest.

| Where a message is seen | Counts as |
| --- | --- |
| Inbox | Wanted |
| First inbox, then spam folder | Spam that the provider missed |
| Spam folder within 15 minutes after arrival, never in the inbox | Spam caught by the provider |
| Spam folder, never in the inbox, found later than that | Origin unclear after an outage, not counted |
| Back from the spam folder in the inbox | Wanted again |

The state is stored at once. It does no harm if the provider empties the spam folder later. If Rspamd does not answer, messages are recorded and scored later. Any other failure is repeated four times.

**Review.** It works at any time and changes nothing:

```sh
docker compose run --rm review NAME
```

Messages of the last three days do not count, because the operator may not have sorted them. These limits were set before the start. They apply to spam that the provider missed, scored **with** the sending server, with at most 1 false alarm in 500 wanted messages:

| Detected spam | Consequence |
| --- | --- |
| At least 50% | Continue with M4 and M5, then move mail in production |
| 20% to 50% | Repeat the learning trial with the new spam. Continue if both together reach 50%, otherwise recommend to end the project. |
| Below 20% | Recommend to end the project |

It takes at least 30 missed spam messages and 500 wanted ones. Otherwise the observation goes on up to 60 days.

## OpenMediaVault

The Compose plugin can manage the pilot like any other project. `APPDATA` stands for the full path of the shared folder for Compose files, `REPO` for the clone of this repository.

1. Create the folders on the server:

   ```sh
   install -d -g users -m 770 APPDATA/rspamd-imap-gateway
   install -d -m 700 APPDATA/rspamd-imap-gateway/config
   install -d -o 99 -g 0 -m 700 APPDATA/rspamd-imap-gateway/state
   ```

   The accounts file goes to `config/accounts.yml`, with the owner and mode from run 2.
2. Add a file named `rspamd-imap-gateway` in the plugin:

   ```yaml
   include:
     - REPO/compose.yml
   ```

3. Its environment holds the settings from [.env.example](../.env.example). There must be no `.env` in `REPO`, so that each setting has one place:

   ```sh
   COMPOSE_PROFILES=observe
   ACCOUNTS_FILE=APPDATA/rspamd-imap-gateway/config/accounts.yml
   STATE_PATH=APPDATA/rspamd-imap-gateway/state
   ```

Use `omv-compose-run rspamd-imap-gateway` instead of `docker compose` for the commands in this document, for example `omv-compose-run rspamd-imap-gateway run --rm review NAME`. Redis and Rspamd keep only caches during observation, in Docker volumes.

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
- **No training.** Bayes needs 200 learned messages per class. Training depends on the text only and can be measured afterwards with the learning trial.
- **Sending server.** Without `provider_domains` SPF and blocklists for it do not run, see [M2](02-TRUSTWORTHY-SCORES.md#checks-without-smtp-context). Only the line with which the provider took the message from outside is used, because the sender can forge all lines below. If it is not clear, the message has the same score in both variants.
- **Few spam messages.** With 30 to 40 the rate of the observation is accurate to about 17 percentage points.
- **Transferred data.** The [external lookups](02-TRUSTWORTHY-SCORES.md#external-lookups) also apply to exported mail. They reveal hashes, domains and IP addresses to others. With `provider_domains` this includes the address of the sending server.
- **Stored data.** `gateway` keeps one row per message for 180 days: times, scores, symbol names, whether the envelope sender was empty, where the message was, and a digest of its header as key. It stores and logs no subject, address, host or Message-ID. Its log contains the login of the account. `evaluate`, `account` and `review` store nothing.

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

**With the sending server.** The same 1,000 wanted and 85 spam messages, still without training. 965 and 85 of them name their sender clearly.

| Threshold | False alarms, without | With | Detected spam, without | With |
| --- | --- | --- | --- | --- |
| 6 | 21 | 21 | 16 (18.8%) | 30 (35.3%) |
| 8 | 8 | 7 | 13 (15.3%) | 19 (22.4%) |
| 9 | 0 | 0 | 10 (11.8%) | 14 (16.5%) |

- The address detects more spam and causes no additional false alarm. Within the limit it is still below 20%.
- Blocklists were asked long after the mail arrived. What they say on arrival is what run 3 measures.
- The report names `DNSWL_BLOCKED` for some wanted mail. A test query right afterwards was answered normally, so the resolver is not locked out. DNSWL is a list of good servers. Without its answer a score is at most too high.
- Two traits of the delivery differ widely. The envelope sender is empty in 41.2% of the spam and 0.2% of the wanted mail. The last transfer was not encrypted in 54.1% and 0.3%. Rspamd gives both almost no points. This was found in the data afterwards, so it is an idea to check with the mail of run 3, which records both, and not a result.

Run 2 has not taken place.

| Question about the provider | Answer |
| --- | --- |
| Capabilities, delimiter, special-use flags | |
| Name of the spam folder | |
| `Delivered-To` compared with the login | |
| `Received` header that names the real sender | |
| Fingerprints before and after observation | |
