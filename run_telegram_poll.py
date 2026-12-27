from telegram import Bot
from dotenv import load_dotenv
import os
import sys
from datetime import datetime, timedelta
import pytz
import asyncio
import argparse

import next_title
from poll_log import PollLog, FAILED, open_sheet

# Environment
load_dotenv()
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("MOVIE_TELEGRAM_ID")

TIMEZONE = pytz.timezone("Asia/Singapore")

# How many of us there are, and how many we need for a call
GROUP_SIZE = 4
QUORUM = 3

# A poll goes out every Monday, so anything older than this is from a previous week
MAX_POLL_AGE = timedelta(days=6)

# "Try again next week sucka" must stay last. The order matches the columns in poll_log.py
OPTIONS = [
    "Sat Afternoon (UK Morning) (NZ Evening)",
    "Sun Afternoon (UK Morning) (NZ Evening)",
    "Try again next week sucka",
]


def get_weekend(now):
    """The Saturday and Sunday of the week that `now` falls in."""
    saturday = now + timedelta(days=(5 - now.weekday()) % 7)
    return saturday, saturday + timedelta(days=1)


def get_question(saturday, sunday, title=None):
    dates = f"{saturday.strftime('%b %d')}-{sunday.strftime('%d')} (GMT+8)"
    if not title:
        return f"Next weekend? {dates}"
    # Telegram allows 300 characters
    return f"{title[:200]} next weekend? {dates}"


def get_next_title(sheet):
    """What we are discussing next, or None if nobody has picked anything new."""
    upcoming = next_title.read(sheet)
    if not upcoming or next_title.is_discussed(sheet, upcoming[0]):
        return None
    return upcoming[0]


class PollRunner:
    def __init__(self, bot, log=None, now=None):
        self.bot = bot
        self.log = log
        self.now = now or datetime.now(TIMEZONE)
        self.log_failed = False

    def write_log(self, action, *args):
        """Updates the Sheet. A Sheet problem must not stop the group getting its messages."""
        if self.log is None:
            return None
        try:
            return action(*args)
        except Exception as e:
            print(f"Could not update the Sheet: {e!r}")
            self.log_failed = True
            return None

    async def get_poll_message(self, max_age=MAX_POLL_AGE):
        """Returns this week's pinned poll, unpinning older ones that were left behind."""
        me = await self.bot.get_me()
        previous_id = None
        while True:
            message = (await self.bot.get_chat(CHAT_ID)).pinned_message
            if not message or not message.poll or not message.from_user or message.from_user.id != me.id:
                return None
            if self.now - message.date <= max_age:
                return message
            if message.message_id == previous_id:
                raise RuntimeError("Could not unpin an old poll")
            previous_id = message.message_id
            await self.unpin(message)

    async def unpin(self, message):
        await self.bot.unpin_chat_message(chat_id=CHAT_ID, message_id=message.message_id)

    def log_poll(self, message):
        saturday, _ = get_weekend(message.date.astimezone(TIMEZONE))
        if self.log:
            self.write_log(self.log.ensure_poll, message.poll.id, saturday.strftime("%d/%m/%Y"))

    async def send_poll(self, title=None):
        # Clear out every earlier poll, so an undecided one can't come back later
        await self.get_poll_message(max_age=timedelta(0))

        saturday, sunday = get_weekend(self.now)
        message = await self.bot.send_poll(
            chat_id=CHAT_ID,
            question=get_question(saturday, sunday, title),
            options=OPTIONS,
            is_anonymous=False,
            allows_multiple_answers=True
        )
        # Pin it so the daily check can find it
        await self.bot.pin_chat_message(chat_id=CHAT_ID, message_id=message.message_id)
        self.log_poll(message)
        print(f"Poll sent and pinned: {message.message_id}")

    async def collect_votes(self):
        """Saves who voted for what. Telegram only keeps this for 24 hours."""
        if self.log is None:
            print("Google Sheet is not set up, so votes are not being logged.")
            return

        message = await self.get_poll_message()
        if message:
            self.log_poll(message)

        offset = None
        while not self.log_failed:
            # Asking for the next batch tells Telegram it can drop the last one,
            # so that only happens once the last one is saved
            updates = await self.bot.get_updates(offset=offset, allowed_updates=["poll_answer"])
            if not updates:
                break
            answers = [
                (u.poll_answer.poll_id, u.poll_answer.user.first_name, u.poll_answer.option_ids)
                for u in updates if u.poll_answer and u.poll_answer.user
            ]
            self.write_log(self.log.record_votes, answers)
            offset = updates[-1].update_id + 1

    async def finish(self, message, text, result):
        streak = None
        if self.log:
            streak = self.write_log(self.log.record_result, message.poll.id, result)
        if result == FAILED and streak and streak > 1:
            text += f" That's {streak} weeks in a row."
        await self.bot.send_message(chat_id=CHAT_ID, text=text)
        await self.unpin(message)

    async def check_poll(self):
        message = await self.get_poll_message()
        # If there is no poll, we already finished for the week
        if not message:
            print("No active poll to check. Skipping.")
            return

        poll = message.poll
        print([(o.text, o.voter_count) for o in poll.options])
        winners = [o.text for o in poll.options[:-1] if o.voter_count >= QUORUM]

        if winners:
            slots = " or ".join(winners)
            await self.finish(message, f"We on baby. {slots}.", f"Call: {slots}")
        elif poll.total_voter_count >= GROUP_SIZE:
            await self.finish(message, "Everybody voted, but not enough of us agreed. Tough luck suckas.", FAILED)
        elif self.now.weekday() >= 4:  # Friday: last check of the week
            await self.finish(message, "Not enough of us this week. Try again next week suckas.", FAILED)
        elif self.now.weekday() == 3:  # Thursday
            await self.bot.send_message(
                chat_id=CHAT_ID, text="Somebody needs to vote soon or we gonna have trouble.")
        else:
            print("Criteria not met, checking again tomorrow.")


async def main(args):
    log, title, log_failed = None, None, False
    try:
        sheet = open_sheet()
        if sheet:
            log = PollLog.open(sheet)
            if args.send_poll:
                title = get_next_title(sheet)
    except Exception as e:
        print(f"Could not open the Sheet: {e!r}")
        log_failed = True

    async with Bot(token=TOKEN) as bot:
        runner = PollRunner(bot, log)
        if args.send_poll:
            await runner.send_poll(title)
        elif args.collect_votes:
            await runner.collect_votes()
        elif args.check_poll:
            await runner.collect_votes()
            await runner.check_poll()

    # Show the run as failed on GitHub if the Sheet is out of date
    if log_failed or runner.log_failed:
        sys.exit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Movie Poll Bot Runner")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--send_poll", action="store_true", help="Send and pin a new poll")
    group.add_argument("--check_poll", action="store_true", help="Save votes and check the current pinned poll")
    group.add_argument("--collect_votes", action="store_true", help="Save who voted for what")

    asyncio.run(main(parser.parse_args()))
