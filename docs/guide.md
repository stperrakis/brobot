# Guide

## Safety

The AI model only gives an opinion. In tests, `qwen2.5:3b` obeyed instructions hidden in an email and
claimed 100% confidence for everything. So Python requires independent evidence before marking an
email as read: bulk-mail headers, no sensitive words or requests, and no attachment. When in doubt,
the email stays unread, so expect some routine emails to stay unread too. Word lists can miss
things: that is what dry-run mode is for. BroBot adds and removes only its own six `AI/…` labels, and
never changes the emails and senders that you protect.

## Reports and instructions by email

**Instructions.** Send an email from your Gmail account to the same Gmail address, and leave the
subject empty. The assistant reads it at the next check. You can write normally, for example:

- `status` (or: what do I have this week?)
- `pause`, `resume`, check my emails every 30 minutes
- I never care about LinkedIn emails
- never change emails from name@example.org, emails from univ.example are academic
- remind me to send the slides, task 12 is done
- lunch with Marie tomorrow at 12:30 (you still approve it in the dashboard)

Only emails that Gmail itself marked as sent by you, to yourself alone, are followed. A forged sender
is not enough, and neither is another address of yours. It is not possible by email to approve,
change or delete calendar events, to leave dry-run mode, or to send, delete or archive emails.
Anyone who can use your Gmail account can give instructions, so protect it with 2-step verification.

**Reports.** The assistant puts a message in your own inbox when an email needs your attention, when
there is something new in your calendar, and to answer an instruction. It does this at most twice
per check. Links from emails are left out. This needs one more permission, which allows adding
messages to your own mailbox but not sending any: in the settings, under **Google account**, choose
"Read, and put reports in my inbox" and connect again. Tick every box. No restart is needed. This also works in dry-run mode,
where a report is the only thing that is added to Gmail. Both
features can be switched off in the settings.

## Draft replies

The assistant writes a draft reply when an important email from a real person needs an answer. It
skips bulk mail, protected senders, senders that Gmail could not confirm, emails that ask for the
answer to go to another address, and conversations that you already answered or started to answer.
For any other email, use "Draft a response" in the dashboard. A draft takes the Pi a few minutes.

The model does not know your plans, so it should leave blanks like `[yes / no]` for you. Small
models still make mistakes: read every draft before you send it. Links are removed from drafts. In
dry-run mode, drafts stay in the dashboard. After going live, they are saved in Gmail's Drafts, in
the same conversation. Drafts that you did not ask for can be switched off in the settings.

You can change a draft in the dashboard. If it is already in Gmail, it is changed there too, unless
you changed or sent it in Gmail first.

"Read the email" loads the text from Gmail each time.

## Training data

The assistant collects examples, so that you can fine-tune a model later on a computer with a GPU.
For each email it stores what the model read (up to 1,500 characters of the text) and what it
answered. Your decisions turn them into training examples: a changed class or importance, an
approved, changed or rejected event, a finished or dismissed task, and an edited draft. It also
reads the replies you sent in the last 30 days to emails that the assistant knows.

Download the files under "Your training data" in the settings:

- `sorting.jsonl` and `replies.jsonl`: one chat (`messages`) per line, which most fine-tuning tools
  accept. `source` tells where the answer comes from: corrected, confirmed, edited or sent.
- `actions.jsonl`: everything you did in the dashboard. Useful for analysis, not for training.

Replies that you really sent contain your decisions ("yes, Tuesday is fine"). A model trained on
them learns your style, but may also start to decide for you. Prefer edited drafts that still have
blanks, or put blanks back before training.

The data stays in the database on the Pi, and so also in its backups. It contains private emails, also
from other people. You can switch the collection off and remove all examples in the settings.

## Settings

Everyday settings are in the dashboard. `.env` holds the rest; see the comments in `.env.example`.
Run `sudo systemctl restart brobot` after changing `.env`. The firewall rule is for port 8000; if you change
`BIND_PORT`, change it there too.

**Speed.** On a Pi 4, one email takes about 1.5 to 4 minutes. New emails wait in a queue, newest
first. The model uses 2 GB of memory while it works and is unloaded after each sync. To change the
model, run `ollama pull <name>` and select it in the settings. To see how a model handles sample
emails, run `.venv/bin/python -m scripts.try_model`.

**Dashboard.** The bar at the top shows how far the current email check is and roughly how long it
still takes, or the time until the next one. The estimate uses the speed of the last emails. The
calendar has a month and a week view with events, deadlines and proposals. Events more than 60 days
ahead, and past ones, are read from Google when you open them and can only be changed in Google.

**Raspberry Pi panel.** The lower left corner shows CPU and GPU load, temperature, memory and disk. It
is read from kernel files every 5 seconds, only while the page is visible.

**Your taste.** The assistant learns from you in two ways, and from the importance bar:

- When you change the class of an email in the dashboard, later emails from the same address are
  filed the same way. One correction is enough for newsletters and shops, two for a person.
- In the settings, "What matters to you" is a short text that the model reads with every email.

The importance bar (low, medium, high) under each email works the same way: your last choice for an
address is used for its next emails. High keeps them unread and lists them under "Important". Low
and medium take them off that list unless they are urgent, and low also stops automatic drafts.

A correction never allows more emails to be marked as read. Your text can: if you write that you do
not care about something, the model may call it routine. The fixed safety rules still apply to every
email, so one that mentions an invoice, a request or another sensitive subject stays unread.

**Academic.** The label `AI/Academic` is set for your academic senders (a list in the settings, with
OpenReview, CMT and big venues at the start. Add your own university there), calls for papers, and emails about
research. Your academic senders are always important, and "needs action" if something must be done.
Their domain must be confirmed by Gmail or by RENATER, the mail relay of French universities. An invitation to
publish or speak that comes directly from an unknown venue and has typical signs of a predatory one
is filed as spam-like. The app does not move it to the Spam folder. In the Spam folder, such emails
are never suggested as real.

**Spam.** After the inbox, each sync looks at new emails in the Spam folder (last 30 days) and
shows possible real ones under "Maybe not spam". It never moves or changes them. "Probably real"
needs a sender you wrote to or protected, and a sender domain confirmed by Gmail. Be careful with
all others: they may be forged. After you choose "Not spam" in Gmail, an email older than
`LOOKBACK_DAYS` is not analysed again as part of the inbox.

## Backup

```bash
.venv/bin/python -m scripts.backup
```

For a daily copy at 03:30, run `crontab -e` and add:

```
30 3 * * * cd /path/to/brobot && .venv/bin/python -m scripts.backup
```

Backups stay on the same machine, so copy `backups/` to another machine too. They contain senders, subjects
and summaries, so keep them private. To restore: stop the service, delete `data/assistant.db-wal`
and `data/assistant.db-shm`, copy a backup to `data/assistant.db`, and start the service.

`secrets/` and `.env` are not in the backups. You can create them again.

## Security

- `secrets/` and `.env` are readable only by your user, and are not encrypted. Anyone with that
  account or the disk can use them. If the machine is lost, remove the app at
  <https://myaccount.google.com/connections>.
- The dashboard has one password, stored as a scrypt hash. After 8 wrong attempts it blocks logins
  for 10 minutes. Sessions last 72 hours.
- The database stores senders, subjects and AI summaries. While training data is collected, it also
  stores the text that the model read (up to 1,500 characters per email) and your replies.

## Problems

| You see | Do this |
|---|---|
| `Google access expired or was revoked` | **Connect again** in the settings, with the same permission as before. This is normal every 7 days in "Testing" mode, see step 4 of [Connect Google](google.md) |
| `Ollama is not reachable` | `systemctl status ollama`. Emails wait and are processed later |
| `Invalid host header` | Add the name or address you typed to `ALLOWED_HOSTS` |
| Failed emails on the overview | **Sync now** tries them again. The log shows the reason |
| Forgotten password | Run `.venv/bin/python -m scripts.set_password`, then `sudo systemctl restart brobot` |
| The dashboard does not open | `journalctl -u brobot -n 50` shows the log |

## Code

```
app/services/policy.py       safety rules: what may be marked as read
app/services/classifier.py   prompt and validation of the model's answer
app/services/task_extractor.py  date checks, tasks, deadlines, proposals
app/services/commands.py     what an email to yourself can do
app/services/reports.py      reports in your inbox
app/services/replies.py      which emails get a draft reply, and its prompt
app/services/training.py     examples for fine-tuning
app/api/todo.py              the to-do list in the side bar
app/services/gmail.py, calendar.py, google_auth.py, google_connect.py  Google access
app/scheduler/               the sync itself and its timer
app/api/, app/security/      dashboard API, login, sessions, headers
app/static/                  dashboard, plain HTML, CSS and JavaScript
```
