# Usage records

How the owner of an install sees what its accounts do, and what each account can do about it.
On screen the feature is called 使用记录 (usage records) and 我的数据 (my data); the owner page is in
English.

It is meant for one server that you run and that sellers sign in to. An install that a seller runs
alone stays private: nothing is ever sent to the author of the software or to anyone else.

## What is recorded

| Table | One row for | Holds |
|---|---|---|
| `usage_choices` | each answer to the notice and each turn of the switch | on or off, which version of the notice, where it was answered |
| `usage_events` | each page opened, action, background run and failed request | its name from a fixed list, day and time, how long it took, whether it worked, for uploads the number, kinds and size of the files |
| `usage_model_calls` | each call of an AI model | provider, model, kind of work, tokens, cost at list price, whose key paid |
| `sales_totals` | a month, platform, currency and source | sales, orders, units, refunds; a figure that is not known is empty, never zero |

Everything belongs to a company and is deleted with it. The four tables come with migration
`0026_usage_records`; a local SQLite install gets them when it starts.

**Never recorded:** what a seller types, what a model answers, names of files, products and creators,
anything about buyers, keys, passwords, IP addresses, and the text of an error. An error is kept as the
code the app answered with or as the name of its class.

`agent_team/acquisition_packs/usage.yaml` is the only list of names that can be stored. It is checked
when the app starts, and `tests/test_usage_catalogue.py` fails when a new request that changes
something is not on it, so a new feature cannot be forgotten.

## Rules

- **Asked first.** The sign-up form shows the notice and says so to the server. An account from before
  is asked on top of its next page. Until then nothing is recorded. A change of what is recorded needs a
  new `notice` date in `usage.yaml`, which asks everybody again.
- **Off means off.** With the switch off nothing more is recorded, and the sales totals are deleted at
  once. Older records stay until they are deleted (one click beside the switch) or too old.
- **Not recorded is not zero.** The owner page names such an account and shows no figures for it.
- **Never in the way.** Recording that fails is noted in the log by the name of the error alone. No
  page and no run stops because of it.
- **Kept for a time.** Every night at 04:20 (`usage-nightly`) records older than `USAGE_KEEP_DAYS` go, and
  the sales totals are worked out again.

## Sales

Worked out again from the stored rows and results after every upload that can change them
(`sales_totals.py`). The sources overlap and none is complete, so they are never added together:

| Source | What it is | What it leaves out |
|---|---|---|
| Creator orders | TikTok Shop orders that came through creators, without cancelled ones | the shop's own sales |
| Ad sales | Amazon sales credited to ads | all other sales |
| Traffic report | Amazon sales of the period the seller typed in | orders, refunds, and the split by month unless the period is exactly one month |
| Reconciliation | the orders of the settlement files; the same order counts once | refunds, in results from before this feature |

The column names of several of these exports are still unconfirmed (see CLAUDE.md), so the totals are
as good as the readers. No real file of a seller has been through this feature.

## The owner page

`/owner`, linked in 全部页面 beside the chat for the owner alone; everyone else gets a 403 from
`/api/owner/*`. The card on top, "Who can sign in", is about accounts and not about usage records (`access.py`,
`docs/ops.md` §2). It shows the last sign-in and a history from the audit log for every account, also when
its records are switched off; the help page says so. Since email can be set up it also says whether an address
is confirmed and when somebody asked for a password link by email. The notice itself was not changed for it.

Above it stand two more cards that are no usage records either:

- **Problems** (`owner_watch.py`): whether timed work, email and the disk are fine, and which work failed in the
  last 14 days, for whom and why in a few plain words. It is read from `runs`, `acq_drafts`, `scheduled_jobs` and
  `deliveries`, so it also shows accounts that switched their records off. The text of an error never gets there,
  because it can hold a file name, a customer or a key.
- **Messages** (`support.py`): what sellers wrote to the owner, and the answers.

The `notice` date was not changed for them: it asks everybody again about the four tables above, and stops
recording until they answer, but nothing new goes into those tables. The help page says what the owner sees
whatever the switch says.

The owner is the account named in `OWNER_EMAIL`, else the first account of the
install. When `OWNER_EMAIL` names no account, nobody gets in. `usage_report.py` adds everything up on each
request. Visits end after a pause of 30 minutes, so the minutes are an estimate. Every table can be
downloaded as CSV; a name that starts like a formula is made harmless.

## A copy, and the end

`account_data.py` answers for each table and each folder whose it is, for both the copy (a ZIP file) and
the deletion. A new table without an answer stops both and fails `tests/test_account_data.py`.

Deleting an account needs its password, waits for work that is running, and is refused for the owner.
It removes all rows and files. One empty row stays in `companies` (`deleted:<number>`), because SQLite
would give the number, and with it any folder left behind, to the next account. The folder of
自动收取文件 is the seller's own and stays. Backups are not touched: see `docs/ops.md`.

## Settings (`.env`)

| Variable | Meaning | Default |
|---|---|---|
| `OWNER_EMAIL` | who may open the owner page | the first account |
| `SITE_CONTACT` | whom sellers can ask about their data, shown in 设置 | empty |
| `USAGE_RECORDS` | `0` records nothing on this install | on |
| `USAGE_KEEP_DAYS` | how long records stay | 365 |

## Before you invite anyone

- Set `OWNER_EMAIL` and `SITE_CONTACT`.
- If you set up email, the mail service sees the address of every seller it writes to and the text of
  each mail. `docs/help/data-security.md` says so to the sellers.
- **Have a lawyer check the notice and the help page** (`docs/help/usage-records.md`). They were written by
  software, not by a lawyer. China's Personal Information Protection Law can apply to sellers in China even
  when the server is elsewhere. Its text could not be opened while this was built, so nothing here was
  checked against it. Places to start: [CMS](https://cms.law/en/chn/publication/prc-promulgated-personal-information-protection-law),
  [DigiChina, Stanford](https://digichina.stanford.edu/work/translation-personal-information-protection-law-of-the-peoples-republic-of-china-effective-nov-1-2021/).
- The person who runs the server can reach everything on it, not only these records. The help page says so.
