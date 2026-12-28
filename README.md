# BroBot 🤖

A private email and calendar assistant that runs on your own Raspberry Pi.

BroBot checks your Gmail, sorts new emails with a local AI model, finds tasks and deadlines, writes
draft replies and proposes calendar events that you approve in a web dashboard. There is no cloud
AI: the text of your emails goes from Google to your Pi and stays there.

![The BroBot dashboard with made-up data](docs/screenshot.png)

*The picture shows made-up data.*

## What it does

- **Sorts your inbox.** Gives each email a class, an importance and a short summary, and explains why.
- **Finds tasks and deadlines.** They appear in a to-do list: today, next 3 days, later.
- **Proposes calendar events.** Nothing is added until you approve it.
- **Writes draft replies** to important emails from real people. You edit and send them yourself.
- **Checks the Spam folder** for real emails that ended up there.
- **Knows academic email.** Labels conferences and calls for papers, and recognises predatory venues.
- **Learns from you.** Correct a class or an importance, and similar emails follow.
- **Works by email too.** Send yourself an email without a subject, such as "remind me to send the
  slides", and it answers with a report in your inbox.
- **Collects training data** on your Pi, so that you can fine-tune your own model later. This stores
  parts of your emails. It is on at first, and you can switch it off in the settings.
- **Shows the rest at a glance:** month and week calendar, clocks for other cities, and the load and
  temperature of the Pi.

## What it never does

| | |
|---|---|
| Send, delete or archive an email | Not possible: there is no code for it |
| Change your calendar by itself | Only when you click, and deleting asks for confirmation |
| Mark an uncertain email as read | Only routine bulk email, and only if every fixed safety check agrees |
| Trust the AI, or an email | The AI gives an opinion. Python code decides what is allowed |

It starts in **dry-run mode**: it reads and sorts, but changes nothing in Gmail or in your calendar.
The only thing it may add are its own reports in your inbox, if you allow that.

## Where it runs

| | |
|---|---|
| Computer | Built for and tested on a Raspberry Pi 4 (8 GB). Other Linux computers should work, but are not tested |
| Memory | The default model needs about 2 GB while it works, and BroBot itself at most 400 MB |
| Disk | About 5 GB free, for Ollama, the model and the program |
| System | Linux with systemd and Python 3.12 or newer, such as Raspberry Pi OS 64-bit (Debian 13) |
| Email | One Gmail account with its Google Calendar |

It uses no graphics card. On a Pi 4, one email takes about 1.5 to 4 minutes, in the background.

## Install

On the Pi, or on the computer where it should run:

```bash
sudo apt install git curl python3-venv
git clone https://github.com/stperrakis/brobot.git
cd brobot
./install.sh
```

The script installs the Python packages inside this folder, asks you for a dashboard password,
installs [Ollama](https://ollama.com) if it is missing (it asks first), downloads the AI model, and
starts BroBot as a service that also starts after a reboot. `./install.sh --help` shows the options.

Then open the dashboard:

- **On the same machine:** <http://localhost:8000>
- **From another computer:** keep this running there, and open the same address:

  ```bash
  ssh -N -L 8000:127.0.0.1:8000 USER@ADDRESS-OF-THE-PI
  ```

Last step: [connect your Google account](docs/google.md). It takes about 10 minutes, because you
create your own free Google app. That way nobody else can reach your emails.

## Go live

Watch it for a few days in dry-run mode. The Activity page shows what it would have done. Then:

1. In the dashboard, open **Settings → Google account**, choose **Read and make changes** and press
   **Connect again**.
2. In the file `.env`, set `DRY_RUN=false`.
3. Run `sudo systemctl restart brobot`.

To go back, set `DRY_RUN=true` and restart.

## Update and remove

```bash
git pull && ./install.sh     # update; your settings and data are kept
./uninstall.sh               # remove the service; your data stays in the folder
```

## Your data

Everything personal is in `.env`, `data/`, `secrets/` and `backups/`. These are in `.gitignore`:
**never publish them.** The keys are readable only by your user, but not encrypted, so anyone with
the disk can use them. If the machine is lost, remove its access at
<https://myaccount.google.com/connections>.

The dashboard needs a password and listens only on the machine itself. Never forward its port on
your router.

## Limits

- Small models make mistakes. Read every draft before you send it. In our tests `qwen2.5:3b` was
  clearly better at drafts than the faster `qwen2.5:1.5b`, which invented facts.
- The safety word lists know English and French, and a little Greek.
- While your Google app is in "Testing" mode, Google disconnects it after 7 days. One click connects
  it again.

## More

- [Connect Google](docs/google.md)
- [Guide](docs/guide.md): all features and settings, backup, problems
- [Remote access](docs/remote-access.md)

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q        # uses a simulated Google and Ollama, never a real account
```

Python with FastAPI, SQLite and APScheduler, and a dashboard in plain HTML, CSS and JavaScript
without a build step. The [guide](docs/guide.md#code) lists the most important files.

## License

The code has the [MIT license](LICENSE). The background picture is by
[Mahdi Bafande on Pexels](https://www.pexels.com/photo/15303330/), under the
[Pexels license](https://www.pexels.com/license/).

BroBot is a personal project, not connected to Google.
