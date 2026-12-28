"""Keeps the "Weekly Polls" tab of the Google Sheet: one row per weekly poll."""
import json
import os

import gspread

TAB_NAME = "Weekly Polls"
HEADER = ["Weekend", "Saturday", "Sunday", "Try again", "Result", "Failed weeks in a row", "Poll ID"]
LAST_COLUMN = "G"

WEEKEND, FIRST_OPTION, RESULT, STREAK, POLL_ID = 0, 1, 4, 5, 6
OPTION_COUNT = 3

OPEN = "Open"
FAILED = "Failed"
NO_RESULT = "No result"


def open_sheet(sheet_id=None):
    """Opens the main Sheet, unless given another one. Returns None if the Google settings are missing, so the poll can run without the Sheet."""
    credentials = os.getenv("GOOGLE_CREDENTIALS_JSON")
    sheet_id = sheet_id or os.getenv("GOOGLESHEET_ID")
    if not credentials or not sheet_id:
        return None
    return gspread.service_account_from_dict(json.loads(credentials)).open_by_key(sheet_id)


class PollLog:
    def __init__(self, worksheet):
        self.worksheet = worksheet
        self.rows = worksheet.get_all_values()
        # gspread returns [[]] for an empty tab
        if not self.rows or not any(self.rows[0]):
            self.rows = [HEADER]
            self._save(0)

    @classmethod
    def open(cls, sheet):
        try:
            worksheet = sheet.worksheet(TAB_NAME)
        except gspread.WorksheetNotFound:
            worksheet = sheet.add_worksheet(title=TAB_NAME, rows=200, cols=len(HEADER))
        return cls(worksheet)

    def _find(self, poll_id):
        for i, row in enumerate(self.rows[1:], start=1):
            if row[POLL_ID] == str(poll_id):
                return i
        return None

    def _save(self, i):
        # Sheet rows count from 1. The two bots have different versions of gspread, and this works in both
        self.worksheet.batch_update([{"range": f"A{i + 1}:{LAST_COLUMN}{i + 1}", "values": [self.rows[i]]}])

    def ensure_poll(self, poll_id, weekend):
        """Adds a row for this poll if there isn't one, and closes any older row left open."""
        if self._find(poll_id) is not None:
            return
        for i, row in enumerate(self.rows[1:], start=1):
            if row[RESULT] == OPEN:
                row[RESULT] = NO_RESULT
                self._save(i)
        row = [weekend, "", "", "", OPEN, "", str(poll_id)]
        self.worksheet.append_row(row)
        self.rows.append(row)

    def record_votes(self, answers):
        """answers: (poll_id, voter name, chosen option numbers), oldest first."""
        changed = set()
        for poll_id, name, option_ids in answers:
            i = self._find(poll_id)
            if i is None:
                continue
            name = name.replace(",", " ")
            for option in range(OPTION_COUNT):
                column = FIRST_OPTION + option
                names = [n for n in self.rows[i][column].split(", ") if n and n != name]
                if option in option_ids:
                    names.append(name)
                self.rows[i][column] = ", ".join(names)
            changed.add(i)
        for i in sorted(changed):
            self._save(i)

    def has_call(self, weekend):
        return any(row[WEEKEND] == weekend and row[RESULT].startswith("Call") and row[POLL_ID]
                   for row in self.rows[1:])

    def failed_streak(self):
        """Failed weeks since the last call or async round. Weeks with no result are ignored."""
        streak = 0
        for row in reversed(self.rows[1:]):
            if row[RESULT] == FAILED:
                streak += 1
            elif row[RESULT] not in (OPEN, NO_RESULT):
                break
        return streak

    def add_result(self, date, result):
        """Adds a row that isn't from a poll, for a discussion that resets the failed weeks."""
        if any(row[RESULT] == result for row in self.rows[1:]):
            return
        row = [date, "", "", "", result, "0", ""]
        self.worksheet.append_row(row)
        self.rows.append(row)

    def record_result(self, poll_id, result):
        i = self._find(poll_id)
        self.rows[i][RESULT] = result
        streak = self.failed_streak()
        self.rows[i][STREAK] = str(streak)
        self._save(i)
        return streak
