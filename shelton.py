import os
import csv
import json
from datetime import datetime
from enum import Enum

import discord
import gspread
from discord.ext import commands
from dotenv import load_dotenv
from oauth2client.service_account import ServiceAccountCredentials

import async_status
import next_title
from poll_log import PollLog
from run_telegram_poll import PollRunner
from telegram_api import TelegramApi


# Environment
load_dotenv()
CREDENTIALS = os.getenv('GOOGLE_CREDENTIALS')
SHEET_ID = os.getenv('GOOGLESHEET_ID')
GUILD = os.getenv("DISCORD_GUILD")
TELEGRAM_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

# The current discussion is kept here, so a restart doesn't lose its title or anyone's score
STATE_FILE = "data/scoring_state.json"


def describe(error):
    """A short reason for people to read. The full error is printed in the terminal."""
    if isinstance(error, gspread.exceptions.APIError) and error.args and isinstance(error.args[0], dict):
        text = error.args[0].get("message", "")
    elif isinstance(error, RuntimeError):
        text = str(error)
    else:
        # Other errors can have links to the sheet in them
        text = type(error).__name__
    return text.strip().rstrip(".") or type(error).__name__


class Shelton(commands.Cog):
    class State(Enum):
        IDLE = 1
        INITIAL_SCORE = 2
        FINAL_SCORE = 3
        PUBLISHING = 4

    def __init__(self, bot):
        self.bot = bot

        self.guild = None
        self.guild_name = GUILD
        self.channels = {}
        self.participants = []
        self.remaining = []
        self.scores = {}
        self.initial_scores = {}
        self.logged = []
        self.state = self.State.IDLE
        self.mode = None
        self.current_date = None

        with open("data/user_info.csv", "r") as f:
            user_info = list(csv.reader(f))
        self.user_name_map = {}
        for x in user_info:
            self.user_name_map[x[1]] = x[0]

        self.current_title = None
        self.current_type = None
        self.current_chooser = None

        scope = ["https://spreadsheets.google.com/feeds",
                "https://www.googleapis.com/auth/spreadsheets",
                "https://www.googleapis.com/auth/drive.file",
                "https://www.googleapis.com/auth/drive"]

        credentials = ServiceAccountCredentials.from_json_keyfile_name(CREDENTIALS + '.json', scope)
        client = gspread.authorize(credentials)
        self.sheet = client.open_by_key(SHEET_ID)

        self.load_state()


    def save_state(self):
        """Saves the current discussion. participants and remaining hold Discord names.

        mode is "initial" or "final" while scoring, and "discussing" in between.
        """
        # Write to a second file first, so a crash can't leave half a file behind
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump({
                "mode": self.mode,
                "title": self.current_title,
                "type": self.current_type,
                "chooser": self.current_chooser,
                "date": self.current_date,
                "participants": self.participants,
                "remaining": self.remaining,
                "scores": self.scores,
                "initial_scores": self.initial_scores,
                "logged": self.logged,
            }, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)


    def load_state(self):
        if not os.path.exists(STATE_FILE):
            return
        with open(STATE_FILE, "r") as f:
            saved = json.load(f)
        self.mode = saved["mode"]
        self.current_title = saved["title"]
        self.current_type = saved["type"]
        self.current_chooser = saved["chooser"]
        self.current_date = saved["date"]
        self.participants = saved["participants"]
        self.remaining = saved["remaining"]
        self.scores = saved["scores"]
        self.initial_scores = saved.get("initial_scores", {})
        self.logged = saved["logged"]
        if self.mode == "initial":
            self.state = self.State.INITIAL_SCORE
        elif self.mode == "final":
            self.state = self.State.FINAL_SCORE


    def is_scoring(self):
        return self.state == self.State.INITIAL_SCORE or self.state == self.State.FINAL_SCORE


    async def find_members(self, names):
        if not names:
            members = list(self.channels["general_voice"].members)
            if not members:
                await self.channels["bot-info"].send(f"No one is in the voice channel")
            return members

        members = []
        for name in names:
            member = discord.utils.get(self.channels["bot-info"].members, name=name)
            if not member:
                await self.channels["bot-info"].send(f"Who the heck is {name}")
            elif member not in members:
                members.append(member)
        return members


    @commands.Cog.listener()
    async def on_ready(self):
        self.guild = discord.utils.get(self.bot.guilds, name=self.guild_name)
        self.channels["bot-info"] = discord.utils.get(self.guild.channels, name="bot-info")
        self.channels["scores"] =discord.utils.get(self.guild.channels, name="scores")
        self.channels["general_voice"] = discord.utils.get(self.guild.voice_channels, name="General")

        await self.channels["bot-info"].send("I'm back baby")

        # Pick up any scoring that was interrupted by a restart
        if self.is_scoring():
            if self.remaining:
                await self.channels["bot-info"].send(
                    f"Still need a {self.mode} score for {self.current_title} from: {', '.join(self.remaining)}. "
                    "If you sent it while I was away, send it again")
            else:
                await self.publish_scores()


    @commands.Cog.listener()
    async def on_message(self, message):
        if isinstance(message.channel, discord.channel.DMChannel):
            if message.author != self.bot.user:
                if self.is_scoring():
                    try:
                        score = float(message.content)
                    except ValueError:
                        await message.channel.send(f"You need to give me a number")
                        return
                    if score < 0 or score > 10:
                        await message.channel.send("Between 0 and 10 please")
                        return
                    if message.author.name not in self.remaining:
                        return
                    self.remaining.remove(message.author.name)
                    self.scores[message.author.name] = score
                    self.save_state()

                    if not self.remaining:
                        await self.publish_scores()


    def append_once(self, key, tab, row):
        """Adds a row to the Sheet, unless that was done before a restart."""
        if key in self.logged:
            return
        self.sheet.values_append(
            tab,
            params={'valueInputOption': 'USER_ENTERED'},
            body={'values': [row]}
        )
        self.logged.append(key)
        self.save_state()


    def log_final_scores(self):
        discussion = [self.current_title, self.current_type, self.current_date, self.current_chooser, "Call"]
        self.append_once("discussion", "Discussions", discussion)

        # Each person's tab is: title, initial score, final score
        for name in self.participants:
            row = [self.current_title, self.initial_scores.get(name, ""), self.scores[name]]
            self.append_once(f"score:{name}", self.user_name_map[name], row)

        # Anyone who left before the final scores still keeps their initial one
        for name, score in self.initial_scores.items():
            if name not in self.participants and name in self.user_name_map:
                self.append_once(f"score:{name}", self.user_name_map[name], [self.current_title, score, ""])


    async def publish_scores(self):
        # Change state before anything else, so another message can't publish the scores twice
        self.state = self.State.PUBLISHING

        if self.mode == "final":
            try:
                self.log_final_scores()
            except Exception as e:
                print(f"Could not log the final scores: {e!r}")
                await self.channels["bot-info"].send(
                    "I couldn't save the scores to the sheet. I still have them, so restart me and I'll try again")
                return

        await self.channels["bot-info"].send(f"{self.mode.capitalize()} scoring has finished")
        for k,v in self.scores.items():
            await self.channels["scores"].send("**{}**: {:.2f}".format(k, v))

        if self.mode == "initial":
            self.initial_scores = self.scores
        self.participants = []
        self.scores = {}
        self.logged = []
        if self.mode == "initial":
            # Hold on to this title until its final scores are in
            self.mode = "discussing"
            self.save_state()
        else:
            self.mode = None
            self.initial_scores = {}
            os.remove(STATE_FILE)
        self.state = self.State.IDLE


    async def initialize_scoring(self, args, mode="initial"):
        assert mode in ["initial", "final"], "Scoring mode can only be \"initial\| or \"final\""

        if self.state != self.State.IDLE:
            await self.channels["bot-info"].send("Can you not see that I am already scoring!")
            return

        # Find participants
        members = await self.find_members(list(args))
        if not members:
            await self.channels["bot-info"].send("I can not find anyone")
            return

        # Everyone needs a tab in the sheet for their final score
        if mode == "final":
            unknown = [m.name for m in members if m.name not in self.user_name_map]
            if unknown:
                await self.channels["bot-info"].send(f"Add {', '.join(unknown)} to user_info.csv first")
                return

        # A new discussion takes its title from the sheet
        is_new = mode == "initial" or self.mode != "discussing"
        if is_new:
            upcoming = next_title.read(self.sheet)
            if not upcoming:
                await self.channels["bot-info"].send("I don't know what we are discussing. Use !next first")
                return
            if next_title.is_discussed(self.sheet, upcoming[0]):
                await self.channels["bot-info"].send(f"We already did {upcoming[0]}. Use !next to pick a new one")
                return

        # Initialize. Do this before asking anyone, so a fast reply isn't missed
        if is_new:
            self.current_title, self.current_type, self.current_chooser = upcoming
            self.initial_scores = {}
            self.current_date = datetime.today().strftime("%d/%m/%Y")
        self.mode = mode
        self.participants = [m.name for m in members]
        self.remaining = list(self.participants)
        self.scores = {}
        self.logged = []
        self.state = self.State.INITIAL_SCORE if mode == "initial" else self.State.FINAL_SCORE
        self.save_state()

        if mode == "initial":
            await self.channels["bot-info"].send("wait "*20, tts=True)
        await self.channels["bot-info"].send(f"{mode.capitalize()} scoring has started")

        if mode == "initial":
            await self.channels["scores"].send("**{}: {}**".format(self.current_date, self.current_title))

        await self.channels["scores"].send(f"**{mode.capitalize()}**")

        for p in members:
            channel = await p.create_dm()
            await channel.send(f"What is your {mode} score?")
        await self.channels["bot-info"].send("Waiting for everyone to give a score")


    @commands.command(name="initial-score",
                      brief="Handle initial scoring process",
                      description="Run the command to start scoring. The bot will DM you for a response. Unless explicitly given, participants will be taken from whoever is in the General voice channel.",
                      usage="!initial-score [person1] [person2] ... [personN]")
    async def initial_score(self, ctx, *args):
        await self.initialize_scoring(args, "initial")


    @commands.command(name="final-score",
                      brief="Handle final scoring process",
                      description="Run the command to start scoring. The bot will DM you for a response. Unless explicitly given, participants will be taken from whoever is in the General voice channel.",
                      usage="!final-score [person1] [person2] ... [personN]")
    async def final_score(self, ctx, *args):
        await self.initialize_scoring(args, "final")


    async def post_poll(self, title):
        """Asks about the next title on Telegram straight away. The poll on Monday is the backup."""
        log, sheet_error = None, None
        try:
            if async_status.is_running(self.sheet):
                print("An async round is running, so there is no poll.")
                return
            log = PollLog.open(self.sheet)
        except Exception as e:
            print(f"Could not open the weekly polls: {e!r}")
            sheet_error = e

        runner = PollRunner(TelegramApi(TELEGRAM_TOKEN), log)
        try:
            is_new = await runner.send_poll(title)
        except Exception as e:
            print(f"Could not post the poll: {e!r}")
            await self.channels["bot-info"].send(
                f"{title} is saved, but the Telegram poll didn't work: {describe(e)}. Check Telegram, and if "
                "there's no new poll pinned, send the same !next again. If it keeps failing, Monday's poll will cover it.")
            return

        # The job on GitHub that collects votes also adds the poll to the sheet if it's missing
        sheet_error = sheet_error or runner.log_error
        if sheet_error:
            await self.channels["bot-info"].send(
                f"The poll is up on Telegram, but Google Sheets didn't save it: {describe(sheet_error)}. You don't "
                "need to do anything, it gets added within about 6 hours. If it's still not in Weekly Polls tomorrow, "
                "tell Aaron.")
        elif is_new:
            await self.channels["bot-info"].send("The poll is up on Telegram")
        else:
            await self.channels["bot-info"].send("The poll is already up on Telegram")


    @commands.command(name="next",
                      brief="Register the next discussion",
                      description="Register the next discussion",
                      usage="!next \"<title>\" <type> <chooser>")
    async def next(self, ctx, *args):
        if len(args) != 3:
            await self.channels["bot-info"].send("It is !next \"<title>\" <type> <chooser>")
            return
        title, media_type, chooser = args

        try:
            if next_title.is_discussed(self.sheet, title):
                await self.channels["bot-info"].send(
                    f"{title} is already in the sheet. If we are doing it again, give it a different title")
                return
            next_title.write(self.sheet, title, media_type, chooser)
        except Exception as e:
            print(f"Could not save the next title: {e!r}")
            await self.channels["bot-info"].send("I couldn't save that to the sheet. Try again")
            return

        await self.channels["bot-info"].send(f"Yooo, we {media_type}ing {title} next")
        await self.post_poll(title)
        if self.mode:
            await self.channels["bot-info"].send(f"Still on {self.current_title} until the final scores are in")


    @commands.command(name="shutdown",
                      brief="Shut the bot down",
                      description="Shuts the bot down.")
    @commands.is_owner()
    async def shutdown(self, ctx):
        await self.channels["bot-info"].send("Bye bye")
        await self.bot.logout()