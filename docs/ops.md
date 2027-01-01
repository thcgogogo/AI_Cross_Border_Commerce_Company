# Operations runbook

How to deploy, back up, restore and monitor Tangent AI on your own server (any
Docker host: a cloud VM, a home server, a NAS). For running it on your own computer,
the README's Quick start is all you need.

Take a server with at least 2 processors and 4 GB of memory.

The server stack runs with **Docker Compose**: an nginx reverse proxy in front of
the Flask app (gunicorn), a separate scheduler worker, PostgreSQL 16 and redis.

```
        ┌─────────┐     ┌────────────────┐     ┌────────────┐
client →│  nginx  │ →   │ app (gunicorn) │ →   │ postgres:16│
        │  :80    │     │   :8000        │     │  (volume)  │
        └─────────┘     └────────────────┘     └────────────┘
                          ┌──────────────┐         ▲
                          │  scheduler   │ ────────┘
                          │ (cron worker)│
                          └──────────────┘
```

- **app** — serves the website + API; runs `alembic upgrade head` on start
  (`RUN_MIGRATIONS=1`). It is the *only* migrator.
- **scheduler** — a separate process running the 定时任务 cron engine (weekly reports, the
  今日晨报, 自动收取文件, the daily 市场情报 collection, the 现金位置 cadence, the nightly attachment
  clean-up). On start it logs the jobs it loaded, by id. It writes a liveness heartbeat
  every minute and guards every job with a Postgres advisory lock, so a job can never
  fire twice even during a rolling deploy.
- **postgres** — data lives in the named volume `pgdata` (survives `docker compose
  down`; only `down -v` deletes it).
- **redis** — shared rate-limit counters for the gunicorn workers (no user data).
- Reports, uploads, photos, videos and the state of the runs live in the named volumes `appdata` /
  `outputs` / `uploads` / `memory`, which the app and the scheduler share.

---

## 1. First deploy (copy-paste)

```bash
# 0. Install Docker Engine + the compose plugin (once per machine), e.g. on Debian/Ubuntu:
#    curl -fsSL https://get.docker.com | sh

# 1. Get the code onto the server.
git clone https://github.com/thcgogogo/AI_Cross_Border_Commerce_Company.git /opt/tangent
cd /opt/tangent

# 2. Create your .env from the template and fill it in.
cp .env.example .env
nano .env                      # set a model key, SECRET_KEY, POSTGRES_PASSWORD,
                               # APP_ENV=production  (see .env.example for the full list)

#    Generate a strong SECRET_KEY, and once more for POSTGRES_PASSWORD (only letters and digits there,
#    because it becomes part of an address):
python3 -c "import secrets; print(secrets.token_hex(32))"

# 3. Build and start everything in the background.
docker compose up -d --build

# 4. Watch it come up; the app logs "migrations applied" then gunicorn boots.
docker compose logs -f app
```

**Nobody can sign in over plain `http://`.** With `APP_ENV=production` the browser sends the sign-in
cookie over HTTPS only. On `http://<server-ip>/` the password is taken and the next page says 登录已过期
(session expired). So before anybody signs in, set up HTTPS: you need a domain that points to the
server and a certificate for it. Put the two files into `certs/` and follow the four steps at the
bottom of `nginx.conf`, or let a load balancer in front do it.

Until then you can look at the site from your own computer. Type this **there**, not on the server,
with your own user and address, leave it open, and open `http://localhost:8080` in Chrome:

```bash
ssh -L 8080:localhost:80 user@your-server
```

Then click **开始使用** — the first account is the owner. Do this right away: until the owner exists,
anyone who reaches the page can claim it.

> **`DATABASE_URL`:** in Compose it is built from `POSTGRES_USER` /
> `POSTGRES_PASSWORD` / `POSTGRES_DB` and points at the `postgres` service, so you
> set the password in one place. To use a managed/external Postgres instead, set
> `DATABASE_URL` explicitly in the `app` and `scheduler` service `environment:` blocks.

> **Who pays for the AI:** with `APP_ENV=production` the model keys in `.env` pay for the **owner's**
> account only. See "Whose key pays" in section 2 before you invite others.

> **Running on domestic models (no Anthropic key):** set `TEAM_MODEL_PRESET=domestic`
> and `DEEPSEEK_API_KEY` in `.env`; every agent plus the internal extraction, audit
> and workflow-writer calls run on DeepSeek. On a reused data volume, clear stale
> Claude entries in `memory_store/model_overrides.json` so the preset governs (a saved
> per-agent choice wins over it).

### 自动收取文件 in Docker (optional)

On a server only the owner's account has 自动收取文件, because a seller cannot put files into a folder of the
server; sellers drop them into 聊天. If yours can reach that folder, set `PICKUP_FOR_EVERYONE=1`.

The folder shown on the 设置 page is inside the container. To drop exports into a folder
on the host instead, mount one into **both** `app` and `scheduler`. Create
`docker-compose.override.yml`:

```yaml
services:
  app:
    environment: {PICKUP_DIR: /app/pickup}
    volumes: ["./pickup:/app/pickup"]
  scheduler:
    environment: {PICKUP_DIR: /app/pickup}
    volumes: ["./pickup:/app/pickup"]
```

```bash
mkdir -p pickup && sudo chown 10001 pickup   # the containers run as uid 10001
docker compose up -d
```

Turn it on on the 设置 page, then put files in `pickup/<the number shown there>/`. The app
only reads them; it needs write access just once, to create that numbered folder. The files
must be readable by uid 10001.

### Upgrading an existing install

Make a backup first (§3), then:

```bash
git pull
docker compose up -d --build     # the app container runs `alembic upgrade head`
docker compose restart nginx     # it remembers the old address of the app container
```

An install from before the `uploads` volume loses the files that were pinned to scheduled finance
checks at this step, as it did at every upgrade. Choose them again on the page of the check.

Migration `0020_oss_drop_business` removes the tables and columns of the old hosted
service (payments, subscriptions, balances, devices, analytics). Accounts, companies,
runs, metrics, schedules and Fusion conversations are kept. Take a backup first (§3).
A local SQLite install does the same cleanup automatically at boot.

Migration `0027_account_access` adds three tables (one-time links, and two that later versions will
use) and changes nothing that is there. A local SQLite install gets them at boot. Back up first (§3)
all the same.

Migration `0028_agent` adds two tables for the agent (`agent_goals`, `agent_days`) and changes nothing
that is there. SQLite gets them at boot.

---

## 2. Accounts

The **first** account becomes the owner, or the one named in `OWNER_EMAIL`. After that sign-up is
closed, and the owner decides on the **owner page** (`/owner`, in English) who may come in. Nothing
there needs a file or a restart. Before you invite others, set in `.env`:

- `APP_BASE_URL` to the address of the site, such as `https://app.example.com`. Every link starts with it.
  Left out, links start with `http://127.0.0.1:8000` and open on your own computer only; the page says so.
- `OWNER_EMAIL`, and `SITE_CONTACT`: whom sellers can write to. A blocked seller is shown it too.

### Whose key pays

On a server (`APP_ENV=production`) every seller's own key pays for the AI they use. `SELLERS_PAY_FOR_AI=0`
turns this off, and then the keys in `.env` pay for everybody, with no limit; `1` turns it on elsewhere.

| | The owner's account | Every other account |
|---|---|---|
| Keys | those in `.env`; 聊天 needs a key on 设置 | their own Alibaba key, entered on 设置 |
| Models | as set in `.env` | `qwen4-max` writes, `qwen3.8-flash` does small jobs, `qwen3.7-plus` searches the web (`models` in `agent_team/acquisition_packs/model_keys.yaml`) |
| Without a key | nothing written by AI | figures as always; the weekly report, the history import, typed questions and written texts ask for a key first |
| Fusion | open | closed: one question there asks several providers at once |

- Set `OWNER_EMAIL`. A server that has no such account gives its keys to nobody.
- A call that does not say for which account it runs is refused. That includes
  `scripts/distill_experience.py`: run it with `SELLERS_PAY_FOR_AI=0` for that one command, and it uses your keys (a line in `.env` wins
  over it).
- Timed work (weekly report, cash position, market news) uses the key of the seller it is for. When there
  is none, or Alibaba refuses it, the job stays switched on and the seller gets **one** message, by the
  channel of that job; 聊天 and 设置 show it until a key works again.
- The daily search for market news stays on your `MI_SEARCH_API_KEY`, once for everybody.
- Sellers see on 设置 what their AI has cost this month, at list prices. Alibaba's bill is what counts.
  You see it for each account on `/owner`.
- The keys lie in the `memory` volume, which the app and the scheduler share. Keep it that way:
  a scheduler that cannot read them can write no report.

What the owner can do:

- **Invite**: type an email address, then either have the app send the invitation (once email is set up,
  see below) or make a link and send it to the seller yourself. It works once, for 7 days
  (`INVITE_DAYS`). **New link** replaces it, **Withdraw** ends it.
  The seller sets a name and a password; the address is that of the invitation. No SMS code is asked
  for, even with `PHONE_VERIFICATION=1`.
- **Reset link**: for a seller who forgot the password and gets no email. It works once, for 24 hours
  (`RESET_LINK_HOURS`), and signs the account out everywhere.
- **Block**: the seller is signed out at once and cannot sign in, scheduled work stops, and work that is
  running ends without sending anything. All data stays. **Unblock** brings everything back. What fell
  due in between is not made up for.
- **History**: sign-ins, password changes, password links asked for by email, and what the owner did,
  from the audit log (§8.2) and the links themselves.

A link you copy is shown once. Whoever has it can use it, so send it only to the person it is for, and make a
new one if it went astray. The server keeps a hash of it and never the link itself. A link that was
sent by email is not shown to you at all. So when it is used, the address belongs to that seller, and the
account says **address confirmed**. A copied link proves nothing about the address.

`SIGNUP_ALLOWED_EMAILS` (commas or spaces, case-insensitive) still works: those addresses can sign up
on the site without a link. Edit `.env`, then `docker compose up -d` to apply.

- **You forgot your own password**:
  ```bash
  docker compose exec app python scripts/reset_password.py you@example.com
  ```
  It asks for the new password twice (at least 8 characters), logs the account out of
  every browser and writes an audit-log row. A seller who still knows the password changes it in 设置.
  With email set up, 忘记密码 on the sign-in page works for you too.
- **How every account uses the app** is on the owner page too. `USAGE_RECORDS=0` records
  nothing; `USAGE_KEEP_DAYS` (365) is how long records stay. Details: `docs/usage-records.md`.
- **Limits of one account.** On a server the files of an account may take `STORAGE_LIMIT_GB` (2), it has
  `WORK_AT_ONCE` (2) larger pieces of work running and `WORK_WAITING` (5) more waiting, and
  `SCHEDULES_PER_ACCOUNT` (5) timed reports switched on. `0` means no limit. Left out, there is none on your own
  computer. More below, under *Limits of one account*.
- **Deleting an account** is done by its user in 设置 → 我的数据, with the password. It removes the
  rows and files of the account. Backups made before still hold them until they are pruned (§3), and
  restoring one brings the account back: delete it again.
- Optional SMS verification for sign-up and reset: `PHONE_VERIFICATION=1` plus the
  `ALIYUN_SMS_*` keys (see `.env.example`). Without a provider, codes go to the log only.

### Limits of one account

| Limit | What happens there |
|---|---|
| Storage, 2 GB | A warning on every page from 80%. At 100% the account cannot upload files or make product videos. Reading, asking, reports, timed reports, downloading, deleting and work that is running go on. **Nothing is ever deleted by itself.** The seller can clear old uploads in 设置 → 存储空间; the reports and figures made from them stay |
| 2 larger pieces of work at a time | The next one says that it waits, and starts by itself. Counted are reports, finance checks, cash forecasts, market reports, the import of older data and product videos |
| 5 more waiting | The seller is asked to wait until one is done |
| 5 timed reports | A sixth cannot be switched on. Timed reports do not wait and do not count as work of the seller, so jobs at 08:00 never keep anybody from working |

The owner page shows under **Storage** what every account uses, and gives a single account more or less room. Your own
account has no storage limit; the other limits hold for it too. An account can end somewhat over its
limit: files take about a third more room once they are encrypted, and reports are never refused. How large the disk should be if everybody filled their room: accounts × limit for the files, three times as much
again for the backups of the files (§3), and a few GB for the rest. Most sellers stay far below, so watch **Storage** and
**Problems** on the owner page instead of buying that at once.

### Terms of use

Every seller accepts the terms before working on your site: with a tick when they sign up, or on top of the page if
they already have an account. The date and the version are kept. You find both on the owner page under **Terms of use**.

- **A lawyer has not checked the text. Let one do it before you rely on it**, together with the notice about usage records
  (`docs/usage-records.md`). The English text for you and the lawyer is `docs/terms.en.md`, also at `/help/terms/en`. The one
  sellers accept is `docs/terms.md`, at `/help/terms`.
- **Four things only you know.** Put them in `.env` and restart. Until then nobody is asked, and nobody can accept a text
  with gaps; the owner page says which ones are open:
  ```ini
  TERMS_OPERATOR=your full name, or the name of your company
  TERMS_ADDRESS=your postal address
  SITE_CONTACT=an email address
  TERMS_LAW=the law that applies and the courts that decide, in Chinese, as your lawyer words it
  ```
- **While a seller has not accepted,** they can read everything, download their data, delete it or the account, write to
  you, switch timed reports off and sign out. They cannot upload or start work. Timed reports that are already on go
  out: the seller set them up, they go to the seller only, and a new version must not stop them without a word.
- **To change the text,** edit both files, then `version` (the day) and `fingerprint` in
  `agent_team/acquisition_packs/terms.yaml`. The owner page gives you the new fingerprint. After a restart every seller
  is asked again. Change the date too when your name, your address or the law changes.
- **The text describes these settings.** With `SELLERS_PAY_FOR_AI=0` or `OWN_MAILBOX_FOR_REMINDERS=0` a sentence of it would
  be untrue, so nobody is asked. The text also says that backups are gone after 8 weeks. That holds when
  `backup.sh` runs every night. Copies in other storage (`BACKUP_REMOTE`) are never deleted by the site: set a
  rule there that deletes files after 8 weeks.
- `TERMS_OF_USE=0` asks nobody. On your own computer nobody is asked anyway.
- Deleting an account deletes the record of what it accepted. Ask the lawyer whether you should keep it.

### Email

Without a mail service the app sends nothing, and everything above works with copied links. With one:

- **A forgotten password**: the seller clicks 忘记密码 on the sign-in page, types the address and gets a
  link that works once, for 30 minutes (`RESET_MAIL_MINUTES`). The page says the same whether or not
  the address has an account. A blocked account gets no mail.
- **Invitations** can be sent from the owner page.
- **After every new password** the account gets a short note, without a link.
- The weekly reports and 今日晨报 that sellers switch on use the same mail service.

**It writes to people with an account and to those you invite, and to nobody else a seller names.**
On a server (`APP_ENV=production`) a payment reminder (催收) to a seller's customer does not go through
your mail service. The seller copies it or opens it in their own mail program, sends it from there and
clicks 标记为已发送; that click holds back the next reminder, as a sent mail does. A mark set by
mistake can be taken back. `OWN_MAILBOX_FOR_REMINDERS=0` lets every account send reminders from your address
again, `1` turns the rule on elsewhere. The reason: Alibaba allows mail only to people who signed up or
agreed, and when somebody complains it freezes the sending addresses of the whole account, which would stop
password links too ([Alibaba's rules](https://help.aliyun.com/zh/direct-mail/getting-started/email-types-supported-by-directmail),
read on 2026-12-28). **Your own account keeps the send button**, so the same can happen with a reminder of
yours. To be safe, send your reminders from your own mailbox as well.

Anybody can type an address on the sign-in page. So one address gets at most 5 password links in 24
hours (`RESET_MAILS_PER_ADDRESS`) and the whole site sends at most 50 (`RESET_MAILS_PER_DAY`). When a limit is
reached, the owner page says so and the visitor is not told. Invitations, notes and reports do not
count, so stay well below what your mail service allows.

**Setting it up.** Any mail service with SMTP works. You need a domain of your own. The steps for
Alibaba's (邮件推送, "Direct Mail"), whose free allowance was 2,000 emails in all and 200 a day on
2026-12-28. **Nobody has tried these steps with this app yet**; they were read on Alibaba's help pages:

1. In Alibaba's console open 邮件推送 and add a sending domain (新建域名). A part of your domain
   just for mail, such as `mail.your-domain.com`, keeps it apart from your other mail.
2. The console shows a few DNS records (ownership, SPF, DKIM, DMARC, MX). Copy each one to where your
   domain is managed, wait, and press the check in the console until all are green
   ([Alibaba's page](https://help.aliyun.com/document_detail/29426.html)).
3. Make a sender address (新建发信地址), such as `no-reply@mail.your-domain.com`, of the type 触发邮件,
   and set its SMTP password (设置 SMTP 密码). Alibaba asks you to wait 10 minutes before the first
   mail ([Alibaba's page](https://help.aliyun.com/document_detail/29427.html)).
4. Put these lines into `.env`, with your own address and password. `SMTP_USER` and `SMTP_FROM` are the
   same sender address:
   ```ini
   APP_BASE_URL=https://app.your-domain.com
   SMTP_HOST=smtpdm.aliyun.com
   SMTP_PORT=465
   SMTP_SSL=1
   SMTP_USER=no-reply@mail.your-domain.com
   SMTP_PASS=the-smtp-password
   SMTP_FROM=no-reply@mail.your-domain.com
   ```
   The host is that of the Hangzhou region; [others have their own](https://help.aliyun.com/zh/direct-mail/smtp-endpoints).
   Port 25 is closed on Alibaba's servers.
5. Restart: `docker compose up -d`, or stop and start `python app.py`.
6. Open `/owner`, press **Send a test email** and check that it arrives, also in the spam folder. When it
   fails, the page says which setting to look at.

Good to know:

- Without `APP_BASE_URL` the links in the mails open on the server only. On a server
  (`APP_ENV=production`) 忘记密码 by email then stays off, and the owner page says why.
- If your mail service offers to count opens or clicks, leave that off. It may put its own address in
  front of the link and so get to see it.
- Alibaba refuses texts that mention WeChat, QQ, QR codes, groups or file sharing, so the mails avoid
  them. Keep such words out of `PRODUCT_NAME`, which stands in every mail. Its rules also ask for an
  unsubscribe link. They do not say whether this includes password mails, and ours have none.
- "Sent" means that the mail service took the mail. Whether it arrived, only its console can say.
- What was not sent in the last 7 days is listed on the owner page, without the address. For a password
  link, the history of the accounts shows whose address it was for.

---

## 3. Backups

Type this on the server, in the folder of the app:

```bash
cd /opt/tangent
./scripts/backup.sh
ls -lh backups/
```

It ends with `[backup] done.` and leaves two files with the date of the day:

| File | What is in it | Kept |
|---|---|---|
| `2027-01-31.sql.gz` | the database: accounts, figures, chats, schedules | the 14 newest, and 8 weekly ones in `backups/weekly/` |
| `2027-01-31.files.tar.gz` | the files: uploads, report PDFs, product photos, clips and videos | the 3 newest, because they are large (`BACKUP_KEEP_FILES` in `.env`) |

**Not in the backup, so keep them yourself:**

- **`.env`.** Copy it once to a safe place that is not this server, such as a password manager, and again
  after each change. Without its `FERNET_KEYS` nobody can read the encrypted texts and files of a backup.
- **The model keys of the sellers.** They lie in the `memory` volume, in `memory_store/model_keys/`, and are
  left out on purpose: a copy of them is as dangerous as the keys. After a restore on a new server each
  seller enters the key again, which takes a minute.
- **The folders of 自动收取文件**, if you mounted `pickup/` yourself (§1).

A backup holds the data of every account. Only the user who made it can read the files. Never put them into
the repository or send them by mail.

**Every night.** Open the list of timed commands:

```bash
crontab -e
```

and add this line at the end (02:30, by the clock of the server):

```
30 2 * * *  /opt/tangent/scripts/backup.sh >> /opt/tangent/backups/backup.log 2>&1
```

When something could not be saved, the script ends with `ERROR` and leaves no file that looks like a
backup; `backups/backup.log` says why. The owner page (`/owner`, under **Problems**) shows when the last good
backup was made, and you get an email when that is more than 36 hours ago (`BACKUP_LATE_HOURS`; set it to 200 if
you make them by hand once a week). While none has ever been made, only the page says so. After a restore the
page shows the day that was brought back, until the next backup.

**A copy elsewhere (recommended).** The backups lie on the same disk as the site. Install
[rclone](https://rclone.org), set up your storage in it (any S3-compatible one), and name it in `.env`:
```ini
BACKUP_REMOTE=oss:my-bucket/tangent
```
Each run then also copies both files there. Old ones are not deleted there.

**Without Docker** (`python app.py`, one SQLite file): stop the app, then copy the four folders `data`,
`outputs`, `uploads` and `memory_store`. `memory_store/model_keys` holds the model keys; see above.

---

## 4. Restore

> **Rehearsed on 2026-12-30** with these containers and invented sellers, both on the same server (4b) and on a
> new one after everything was deleted (4c). The sellers signed in with their old passwords and found their
> figures, reports as PDF, photos, videos, chats and schedules; the site was off for less than ten seconds. It was
> not tried with a large database or on a rented server. So do 4a and 4b once on your own server before you
> invite anybody, while there is nothing to lose.

### 4a. Try whether the newest backup can be read

This changes nothing on the site. Do it once after the first backup, and every few months.

```bash
./scripts/restore.sh check
```

It reads the whole backup into a database of its own, shows how many accounts, reports and so on are in it
beside the numbers of now, and deletes that database again. The numbers of now may be a little higher, because
people went on working. It ends with `This backup can be read.`

### 4b. Bring a backup back

> The site goes back to that day. New accounts, files, reports and messages since then are gone from it, and
> accounts that were deleted since then come back: delete them again. The site is off for some minutes.

```bash
./scripts/restore.sh 2027-01-31
```

It reads the backup first and changes nothing when that fails. Then it shows the numbers and asks; only
`yes` goes on. The database there was and its files are kept, and the last lines say how to remove them
once all is well. Afterwards:

```bash
curl -fsSLk http://localhost/healthz
```

Then sign in, open a report as PDF, a product with photos and an old chat. When the texts look like
`gAAAAA…`, the `FERNET_KEYS` in `.env` are not those of the backup.

The files of a day are kept for a shorter time than the database. For an older day the script takes the files
of the closest day and says so: photos and PDFs that were deleted in between are missing then.

### 4c. A new server

1. Set the server up as in §1, with the `.env` you kept instead of a new one, and wait until
   `docker compose ps` shows the app as healthy. Create no account.
2. Copy the two files of the backup into `/opt/tangent/backups/`, for example from the other storage:
   ```bash
   rclone copy oss:my-bucket/tangent/2027-01-31.sql.gz ./backups/
   rclone copy oss:my-bucket/tangent/2027-01-31.files.tar.gz ./backups/
   ```
3. Bring them back as in 4b. The sellers sign in with their old passwords and enter their model key again.

---

## 5. Checks after a deploy

```bash
# The site and the database answer; the scheduler heartbeat is fresh. (-L and -k, because with HTTPS the
# answer is on the https address, whose certificate is for your domain and not for "localhost".)
curl -fsSLk http://localhost/healthz | python3 -m json.tool
#   → {"status":"ok","db":"ok","scheduler":"<iso>","scheduler_stale":false}

# The schema matches the models (no drift).
docker compose exec app alembic check
#   → "No new upgrade operations detected."
```
Then log in, start a report on the sample data and confirm it finishes and renders.

Stopping the scheduler (`docker compose stop scheduler`) should flip
`scheduler_stale` to `true` within about two minutes while the site stays up;
`docker compose start scheduler` brings it back.

To see that the built-in jobs are loaded, look for `sys-owner-watch`, `sys-market-intel-daily`,
`sys-cash-position-cadence` and `sys-fusion-attachments-prune-nightly` in the start line:

```bash
docker compose logs scheduler | grep running
```

---

## 6. Monitoring & logs

- **Health probe:** `GET /healthz` →
  `{"status","db","scheduler","scheduler_stale"}`. Returns **200** while the DB is
  reachable, **503** when it is not. A stale scheduler shows `scheduler_stale:true`
  but keeps the probe green (a scheduler outage must not take the site down).
- **Structured logs:** the app emits one JSON line per request to stdout
  (`request_id`, `account_id`, `method`, `route`, `status`, `latency_ms`) — view
  with `docker compose logs -f app`. Passwords, API keys, webhook secrets and file
  contents are **never** logged. Every response carries an `X-Request-Id` header.
  Docker keeps the newest 50 MB of each container (`x-logging` in `docker-compose.yml`), so logs cannot
  fill the disk. A container takes a new limit when it is made again, which `docker compose up -d` does.
- **Error tracking (Sentry):** set `SENTRY_DSN` in `.env` to turn it on; unset, Sentry
  stays disabled. Request bodies and cookies are not sent.
- **Scheduler heartbeat:** the scheduler stamps `scheduler_heartbeat` every minute;
  120 seconds without one is reported as stale.
- **Model cost:** each run records its cost at catalog prices in `runs.total_cost_yuan`.
  Your providers' consoles are the source of truth for what you are billed.

### When something goes wrong

You should hear of a fault before a seller has to tell you. The owner page (`/owner`) shows it all under
**Problems** and **Messages**. With email set up (§2), one email to the owner's address says that there is
something to look at: how many pieces of work of which kind failed, and what stopped. It names no account,
no file and no figure.

| What | When you hear of it |
|---|---|
| Work failed or was cut off | in the next round (every 5 minutes) |
| The timed work stopped (`scheduler` container) | after 10 minutes without a sign of life |
| Email stopped working | on `/owner` at once; by WeCom if your own account has a group in its settings, else by email once it works again |
| A disk is nearly full (`DISK_FULL_PERCENT`, 90) | in the next round |
| The last good backup is too old (`BACKUP_LATE_HOURS`, 36) | in the next round |
| A seller wrote | in the next round |

- **At most one email an hour, and none while all is well.** A fault that lasts is mentioned again after a week.
  A warning that could not be sent is tried again after six hours.
- **What only the seller can put right** (no key, a refused key, a file that does not fit) is listed on `/owner`,
  folded, and never sent to you.
- **Work that a restart cut off** ends after an hour without a sign of life (`RUN_SILENT_MINUTES`). The seller reads
  that it was cut off and can start again. Work that was only slow and finishes after all still counts as finished.
- **The worker cannot report its own death**, so the web app watches it, each time something asks `/healthz`.
  Docker does that every 15 seconds. Without Docker, let your monitoring ask for it, and set `RUN_SCHEDULER=0` for
  the web app when `scheduler.py` runs on its own.
- **If the whole server is down, nothing here can tell you.** Only a service outside of it that asks `/healthz` can.
- A page that breaks (HTTP 500) is only in the log and in Sentry. The seller sees an error card with a link
  to write to you, and the code of the error comes along.

**Messages.** 问题反馈 at the bottom of each page opens a private conversation with you. Under Messages, a click
translates one message into English, and your English answer into Chinese, which you see before you send it.
Your own AI key pays for that. The seller finds the answer in the app; the email they get says only that there
is one, because Chinese mail services refuse mail that mentions WeChat or QQ, and the text is private.

### How many sellers fit

`scripts/load_test.py` measures it on your own server. It invites test sellers, lets them open pages, load
reports and photos at the same moment, more and more of them, until the answers get slow, and deletes them
again. No AI is asked, so it costs nothing. The site is slow for everybody meanwhile: run it before you
invite real sellers, or at night, from your own computer or on the server:

```bash
python3 scripts/load_test.py https://app.your-domain.com
```

It asks for the email address and password of the owner. The site takes five sign-ins a minute from one address,
so inviting 40 test sellers and deleting them takes about 20 minutes. Ctrl+C stops it early and still deletes
them. If one is left over, it is named `load-test-…` on the owner page: block it there.

Look at the memory while it runs, because it is what gives way first. When it is full, Linux ends one of the
four web processes. A new one starts by itself, but a report that ran in the old one is lost:

```bash
docker stats --no-stream
```

Measured on 2026-12-30 with these containers, held to 2 processors and 4 GB on a laptop with an Apple chip:

| Sellers working at the same moment | 95 of 100 answers within | The app uses |
|---|---|---|
| 20 | 0.2 s | 1.0 GB |
| 80 | 0.2 s | 1.3 GB |
| 40, with less than half of the processor time | 0.4 s (a photo: 4.6 s) | |

An earlier run on 2026-12-29 was much slower: on the two slow processors of the same laptop, with a slowed disk,
without Docker and with SQLite, 8 at the same moment were fast enough (1.2 s) and 12 were not (2.2 s, a photo up
to 20 s). It is no measurement of the containers above, but a weak rented server may lie closer to it than to
the table. So measure your own. Until then, 20 **invited** sellers on 2 processors and 4 GB is a careful start only
because they hardly ever all work at the same moment: count on about 8 who do. Product photos are the
slowest part, then finance checks. One photo and one video are worked on at a time on the whole
server; the others wait. The database, the scheduler and the rest took another 0.6 GB. The test starts no
reports with AI.

## 7. Day-2 commands

```bash
docker compose ps                      # what's running
docker compose logs -f app scheduler   # tail app + scheduler logs
docker compose restart app             # restart just the app
docker compose exec app alembic current   # current migration revision
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB"'   # a psql shell
docker compose down                    # stop everything (KEEPS data volumes)
docker compose down -v                 # stop AND delete data volumes (destroys the DB!)
```

---

## 8. Security

Everything here is **optional for local use** — with all of it unset, files are
stored as plain files, rate limits use in-process memory and SMS is off, so
`python app.py` runs with zero extra config.

### 8.1 Encryption at rest

Set `FERNET_KEYS` to encrypt uploaded files, report PDFs, and Fusion conversations
and attachments on disk. Comma-separated, NEWEST first: rotate by prepending a new key
(older files still decrypt with the old one).
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Model keys entered on the 模型密钥 page are always encrypted, one file per account and
provider, readable only by the app's user. Without `FERNET_KEYS` the encryption key is
generated once and kept beside them (`memory_store/model_keys/.secret`), which protects a
copied file but not a copied folder, so set `FERNET_KEYS` on a server. When rotating, keep
the old key in the list until sellers have entered their keys again: these files are
rewritten only when a key is saved or tested. The page needs HTTPS (§1) on anything but
your own computer.

### 8.2 Audit log

Security-relevant actions are written to the `audit_log` table (best-effort; a
logging failure never blocks the request): **login**, **password_change** (including
`scripts/reset_password.py`), **download**, and **admin_action**: what the owner did on `/owner`, as
`block cus_…` or `invite link:12`. Each row stores the account id, action,
client IP, a short detail string and a timestamp — **never** a password, API key, one-time link,
file content or webhook secret. The owner page shows it for one account at a time, without IP
addresses and downloads. The switch for usage records does not affect this log.

```bash
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" "$POSTGRES_DB" \
  -c "SELECT created_at, account_id, action, ip, detail FROM audit_log ORDER BY id DESC LIMIT 50;"'
```

### 8.3 Boot-time secret scan

On startup the app walks its served static files and refuses to boot (in production)
if any **known secret value** from the environment appears in one — a guard against a
key being baked into a shipped asset. It reports only the file path and the env var
**name**, never the value. In development it warns instead.

### 8.4 Rate limits with several workers behind a proxy

The image runs gunicorn with **4 workers** behind **nginx**. The compose stack sets
both of these; this is the why, and what to change if your setup differs:

- **`RATELIMIT_STORAGE_URI=redis://redis:6379`** — without a shared backend each
  worker keeps its own counters, so every limit (per-IP sign-in, per-account runs and
  uploads, per-account Fusion turns) is enforced at ~**4×** the configured value. A
  redis blip fails **open** (requests are allowed, never 500'd).
- **`TRUST_PROXY=<hops>`** — the limiter keys on the client IP. Behind a proxy that is
  the **proxy's** IP unless the app trusts `X-Forwarded-For`. Set it to the number of
  proxies in front: **nginx = 1** (the compose default); a load balancer → nginx = **2**.
  ⚠️ Leave it **unset** if the app is exposed directly — trusting `X-Forwarded-For`
  with no real proxy lets a client spoof its IP. (It also makes audit-log IPs accurate.)

```bash
.venv/bin/python -m pytest tests/test_phase8_security.py -q
# SMS codes burn after the attempt cap; the 11th run start in an hour → 429;
# uploads are ciphertext on disk but download intact; audit rows for login + download.
```

---

## 9. Help pages and changelog

- `/help` → `docs/help/*.md` (快速上手 / 常见问题 / 数据安全说明 / 使用记录和你的数据 for sellers,
  给站点所有者 for you; only that last one names settings), re-read per request —
  edit the markdown, refresh, done. Rendered by the escape-first mini-renderer in
  `agent_team/helpdocs.py`.
- `/changelog` → `CHANGELOG.md`. Add a release as a new `## ` heading at the top; every
  account then sees the **新功能** badge until they view the page.
- 问题反馈 opens a private message to the owner for sellers (§6). Visitors get `ISSUES_URL`, else
  `SITE_CONTACT`, else nothing; the owner gets `ISSUES_URL`, else this project's GitHub Issues.
