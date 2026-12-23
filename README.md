# SkoefieBOT

A Discord bot for server onboarding, voice hours, AI questions and music.

## Commands

| Command | What it does |
|---|---|
| `/apply` | Opens the registration form, assigns the KomKol or Kakmerk role and generates an absurd genre-based nickname |
| `/certificate` | Creates a certificate image once you reach 400 hours in voice chat |
| `/leaderboard` | Shows who has spent the most time in voice chat |
| `/ask [question]` | Asks the Gemini AI assistant |
| `/spin [options]` | Picks a random winner from a comma-separated list, e.g. `/spin pizza, burgers, tacos` |
| `/play [song]` | Plays a YouTube link or searches by song name, and queues it if something is already playing |
| `/pause`, `/resume`, `/skip`, `/queue` | Control the music |
| `/stop` | Stops the music, clears the queue and leaves the voice channel |

## Setup

1. Install [Python](https://www.python.org/downloads/) 3.10 or newer.
2. For music, install FFmpeg and a JavaScript runtime ([Node.js](https://nodejs.org/) or [Deno](https://deno.com/)). On Windows, FFmpeg can be installed with `winget install Gyan.FFmpeg`.
3. Copy `.env.example` to `.env` and fill in your Discord bot token and Gemini API key.
4. In your Discord server, give the bot the Manage Roles, Manage Nicknames, Send Messages, Attach Files, Connect and Speak permissions. Create the `KomKol` and `Kakmerk` roles, and drag the bot's role above them.

## Run

On Windows, double-click `Discord_Bot_Runtime.bat`. It installs everything on the first run.

On Linux or a Mac:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python bot.py
```

Voice hours are saved in `bot.db`. Keep that file when moving the bot to another computer.
