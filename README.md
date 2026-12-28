# Movie Bot

Bots that help our group pick a weekend, discuss a title and keep the scores.
Everything is saved in one Google Sheet.

| Bot | What it does | Runs on |
|---|---|---|
| Shelton (Discord) | Picks the next title and collects scores | Your computer |
| Weekly poll (Telegram) | Asks which day suits everyone | GitHub Actions |
| Async rounds (Telegram) | Collects notes and scores without a call | GitHub Actions |

## Run Shelton

You need [uv](https://docs.astral.sh/uv/), a `.env` file (see `.env.example`), the Google key file, and
`data/user_info.csv` with a `name,discord username` line for each person.

```bash
uv run --python 3.9 --with-requirements requirements.txt run.py
```

Stop it with Ctrl+C or `!shutdown`.

| Command | What it does |
|---|---|
| `!next "<title>" <type> <chooser>` | Saves the next title and posts the poll |
| `!initial-score [people]` | Asks for scores before the discussion |
| `!final-score [people]` | Asks for scores after it, then saves everything |

Scoring includes everyone in the General voice channel, unless you name people.

## Weekly poll

- Goes out with `!next`, or on Monday if there isn't one yet.
- Needs three votes for the same day. Checked Tuesday to Friday.
- No new polls while an async round is running.

## Async rounds

- Start after three failed weeks in a row.
- Everyone fills in a Google Form with notes and one score, or skips.
- Reminders go out on Wednesdays.
- Once everyone has answered, with at least three scores, the notes go in a Google Doc and the scores in the Sheet.

To control a round, go to **Actions > Async Round > Run workflow** and pick **Start async now**, **Publish now** or
**Cancel async**.

## Documents

| Document | What it's for |
|---|---|
| Main Sheet | Everything we've discussed, and all the scores |
| Async form | Where people send their notes and score |
| Form answers Sheet | Private answers, until the round is published |
| Notes Doc | Published async notes, with a section for each title |

Tabs in the main Sheet:

| Tab | What's in it |
|---|---|
| Discussions | The master list of titles. Every other tab has to match it |
| One per person | Their initial and final score for each title |
| Next | The title we're doing next |
| Weekly Polls | Who voted for what, and the result |
| Async | Each async round and its status |
| Members | Who the async rounds wait for |
