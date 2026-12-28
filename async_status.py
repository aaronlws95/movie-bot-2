"""Tells both bots whether an async round is running. The rounds are in the "Async" tab of the Google Sheet."""
import gspread

TAB_NAME = "Async"

OPEN = "Open"
TOO_FEW = "Too few answers"
PUBLISHING = "Publishing"
PUBLISHED = "Published"
CANCELLED = "Cancelled"

RUNNING = (OPEN, TOO_FEW, PUBLISHING)


def is_running(sheet):
    try:
        sheet.worksheet(TAB_NAME)
    except gspread.WorksheetNotFound:
        return False
    # The status is in column E, and the latest round is always the last row
    rows = sheet.values_get(f"{TAB_NAME}!A2:E").get("values", [])
    return bool(rows) and len(rows[-1]) == 5 and rows[-1][4] in RUNNING
