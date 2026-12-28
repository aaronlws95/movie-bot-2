"""Runs a discussion without a call: everyone sends notes and a score through a Google Form."""
import argparse
import asyncio
import os
import sys
from collections import namedtuple
from datetime import datetime, timedelta

import gspread
import pytz
from dotenv import load_dotenv
from telegram import Bot

import next_title
from async_status import CANCELLED, OPEN, PUBLISHED, PUBLISHING, RUNNING, TAB_NAME, TOO_FEW
from notes_doc import NotesDoc
from poll_log import PollLog, open_sheet, POLL_ID, RESULT, WEEKEND

load_dotenv()

TIMEZONE = pytz.timezone("Asia/Singapore")
SETTINGS = ["TELEGRAM_BOT_TOKEN", "MOVIE_TELEGRAM_ID", "GOOGLESHEET_ID", "GOOGLE_CREDENTIALS_JSON",
            "NOTES_DOC_ID", "ASYNC_FORM_URL", "ASYNC_ANSWERS_ID"]

# Failed weeks in a row before we go async, and how many answers we need to publish
FAILED_WEEKS = 3
QUORUM = 3
REMINDER_DAY = 2  # Wednesday

HEADER = ["Title", "Type", "Chosen by", "Started", "Status", "Last reminder", "Earlier form answers"]
TITLE, TYPE, CHOOSER, STARTED, STATUS, REMINDED, EARLIER = range(7)

MEMBERS_TAB = "Members"

# Sent when a round starts. {verb}, {title} and {link} get filled in, like "watch", "Dune" and the form
START_MESSAGE = "We all busy AF, so {verb} {title} and fill in the async form: {link}"
DATE = "%d/%m/%Y"

# score is None if they skipped
Answer = namedtuple("Answer", "name score notes")


def same(a, b):
    return a.strip().lower() == b.strip().lower()


def read_answers(rows, earlier, members):
    """Each member's latest usable answer in this round. The form doesn't ask for a title, so this
    skips the answers that were already there when the round started. rows: oldest answer first."""
    if not rows:
        return {}
    header = [cell.lower() for cell in rows[0]]
    column = {}
    for key in ("name", "skip", "score", "notes"):
        matches = [i for i, cell in enumerate(header) if key in cell]
        if not matches:
            raise ValueError(f'The form has no question with "{key}" in it')
        column[key] = matches[0]
    answers = {}
    for row in rows[1 + earlier:]:
        cell = {key: row[i].strip() for key, i in column.items()}
        name = next((m for m in members if same(m, cell["name"])), None)
        if not name:
            continue
        if cell["skip"]:
            answers[name] = Answer(name, None, "")
            continue
        try:
            score = float(cell["score"].replace(",", "."))
        except ValueError:
            continue
        if 0 <= score <= 10:
            answers[name] = Answer(name, score, cell["notes"])
    return answers


class AsyncRound:
    def __init__(self, sheet, form_answers, doc, say, form_url, now=None):
        self.sheet = sheet
        self.form_answers = form_answers
        self.doc = doc
        self.say = say
        self.form_url = form_url
        self.now = now or datetime.now(TIMEZONE)

        try:
            self.tab = sheet.worksheet(TAB_NAME)
        except gspread.WorksheetNotFound:
            self.tab = sheet.add_worksheet(title=TAB_NAME, rows=100, cols=len(HEADER))
            self.tab.update(values=[HEADER], range_name="A1:G1")
        self.rounds = self.tab.get_all_values()[1:]
        self.members = [row[0].strip() for row in sheet.worksheet(MEMBERS_TAB).get_all_values()[1:] if row[0].strip()]
        self.polls = PollLog.open(sheet)

    # The round in progress is always the last row
    def current(self):
        if self.rounds and self.rounds[-1][STATUS] in RUNNING:
            return self.rounds[-1]
        return None

    def save(self, **changes):
        row = self.rounds[-1]
        for column, value in changes.items():
            row[{"status": STATUS, "reminded": REMINDED}[column]] = value
        number = len(self.rounds) + 1
        self.tab.update(values=[row], range_name=f"A{number}:G{number}")

    def today(self):
        return self.now.strftime(DATE)

    def get_answers(self):
        return read_answers(self.form_answers.get_all_values(), int(self.rounds[-1][EARLIER]), self.members)

    def is_call_confirmed(self):
        """True until the end of the weekend that the latest poll settled on."""
        polls = [row for row in self.polls.rows[1:] if row[POLL_ID]]
        if not polls:
            return False
        poll = polls[-1]
        if not poll[RESULT].startswith("Call"):
            return False
        sunday = datetime.strptime(poll[WEEKEND], DATE).date() + timedelta(days=1)
        return self.now.date() <= sunday

    def reset_failed_weeks(self, result):
        self.polls.add_result(self.today(), result)

    async def check(self):
        """The daily run."""
        current = self.current()
        if not current:
            await self.add_late_answers()
            if self.polls.failed_streak() >= FAILED_WEEKS:
                await self.start(is_manual=False)
            return

        title = current[TITLE]
        if current[STATUS] == PUBLISHING:
            # The last run stopped halfway
            await self.publish()
        elif next_title.is_discussed(self.sheet, title):
            self.save(status=CANCELLED)
            self.reset_failed_weeks(f"Call: {title}")
            await self.say(f"We had the call for {title}, so the async round is off.")
        elif self.is_call_confirmed():
            print("A call is planned, so the round is paused.")
        else:
            await self.follow_up(current)

    async def follow_up(self, current):
        title = current[TITLE]
        answers = self.get_answers()
        missing = [m for m in self.members if m not in answers]
        scored = [a for a in answers.values() if a.score is not None]

        if len(scored) >= QUORUM and not missing:
            await self.publish()
        elif not missing:
            if current[STATUS] != TOO_FEW:
                await self.say(f"Everybody answered for {title}, but only {len(scored)} of us did it. "
                               f"We need {QUORUM}. Changed your mind? {self.form_url}")
                self.save(status=TOO_FEW)
        elif self.now.weekday() == REMINDER_DAY and self.today() not in (current[STARTED], current[REMINDED]):
            await self.say(f"Still waiting on {', '.join(missing)} for {title}. {self.form_url}")
            self.save(reminded=self.today())
        else:
            print(f"Waiting for {len(missing)} more.")

    async def start(self, is_manual=True):
        if self.current():
            print("There is already an async round.")
            return
        upcoming = next_title.read(self.sheet)
        if not upcoming or next_title.is_discussed(self.sheet, upcoming[0]):
            # The daily run only asks once a week
            if is_manual or self.now.weekday() == REMINDER_DAY:
                await self.say("We should go async, but nobody has picked anything. Somebody use !next on Discord.")
            return
        title = upcoming[0]
        earlier = max(len(self.form_answers.get_all_values()) - 1, 0)
        row = [title, upcoming[1], upcoming[2], self.today(), OPEN, "", str(earlier)]
        self.tab.append_row(row)
        self.rounds.append(row)
        # The type from !next is already a verb, apart from "listen", which needs a "to"
        verb = upcoming[1].strip().lower() or "discuss"
        if verb == "listen":
            verb = "listen to"
        await self.say(START_MESSAGE.format(verb=verb, title=title, link=self.form_url))

    def add_score(self, title, answer):
        """The one async score is a final score, so the initial score stays blank."""
        titles = self.sheet.values_get(f"{answer.name}!A2:A").get("values", [])
        if any(row and same(str(row[0]), title) for row in titles):
            return
        self.append(answer.name, [title, "", answer.score])

    def append(self, tab, row):
        self.sheet.values_append(tab, params={"valueInputOption": "USER_ENTERED"}, body={"values": [row]})

    def get_details(self, current):
        """The lines under the title in the notes Doc."""
        started = datetime.strptime(current[STARTED], DATE)
        return "\n".join([
            f"Type: {current[TYPE].capitalize()}",
            f"Chosen by: {current[CHOOSER]}",
            f"Started: {started.day} {started:%B %Y}",
            f"Published: {self.now.day} {self.now:%B %Y}",
        ])

    async def publish(self):
        """Every step here can safely run again, in case the last run stopped halfway."""
        current = self.current()
        if not current:
            print("There is no async round to publish.")
            return
        title, media_type, chooser = current[TITLE], current[TYPE], current[CHOOSER]
        answers = self.get_answers()
        scored = [answers[m] for m in self.members if m in answers and answers[m].score is not None]
        if not scored:
            await self.say(f"Nobody has sent anything for {title} yet, so there is nothing to publish.")
            return
        if current[STATUS] != PUBLISHING and next_title.is_discussed(self.sheet, title):
            print(f"{title} is already in Discussions. The next daily run will cancel this round.")
            return

        self.save(status=PUBLISHING)
        link = self.doc.add_section(title, self.get_details(current), scored)
        for answer in scored:
            self.add_score(title, answer)
        if not next_title.is_discussed(self.sheet, title):
            self.append("Discussions", [title, media_type, self.today(), chooser, "Async", link])
        self.reset_failed_weeks(f"Async: {title}")
        scores = "\n".join(f"{a.name}: {a.score:g}" for a in scored)
        await self.say(f"The notes for {title} are in.\n{scores}\n{link}")
        self.save(status=PUBLISHED)

    async def cancel(self):
        """Drops the round without publishing anything, so the weekly polls can carry on."""
        current = self.current()
        if not current:
            print("There is no async round to cancel.")
            return
        if current[STATUS] == PUBLISHING:
            print("This round is already being published. The next daily run will finish it.")
            return
        # Start counting failed weeks again, or the next daily run could go straight back to async.
        # The date keeps this apart from an earlier cancelled round with the same title
        self.reset_failed_weeks(f"Async cancelled: {current[TITLE]} ({self.today()})")
        self.save(status=CANCELLED)
        print(f"Cancelled the async round for {current[TITLE]}.")

    async def add_late_answers(self):
        """People who skipped can still answer for the latest title."""
        if not self.rounds or self.rounds[-1][STATUS] != PUBLISHED:
            return
        title = self.rounds[-1][TITLE]
        for answer in self.get_answers().values():
            if answer.score is None:
                continue
            titles = self.sheet.values_get(f"{answer.name}!A2:A").get("values", [])
            if any(row and same(str(row[0]), title) for row in titles):
                continue
            self.doc.add_answer(answer)
            self.add_score(title, answer)
            await self.say(f"{answer.name} added notes for {title}. {self.doc.find_section(title)}")


async def main(action):
    missing = [name for name in SETTINGS if not os.getenv(name)]
    if missing:
        print(f"Async rounds are off. Missing: {', '.join(missing)}")
        # Someone who pressed a button should see that it didn't work
        sys.exit(0 if action == "check" else 1)

    sheet = open_sheet()
    form_answers = open_sheet(os.environ["ASYNC_ANSWERS_ID"]).get_worksheet(0)
    async with Bot(token=os.environ["TELEGRAM_BOT_TOKEN"]) as bot:
        async def say(text):
            await bot.send_message(chat_id=os.environ["MOVIE_TELEGRAM_ID"], text=text)

        async_round = AsyncRound(sheet, form_answers, NotesDoc.from_env(), say, os.environ["ASYNC_FORM_URL"])
        actions = {
            "check": async_round.check,
            "start": async_round.start,
            "publish": async_round.publish,
            "cancel": async_round.cancel,
        }
        await actions[action]()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Async discussion runner")
    parser.add_argument("action", choices=["check", "start", "publish", "cancel"])
    asyncio.run(main(parser.parse_args().action))
