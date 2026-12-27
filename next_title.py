"""The title we are discussing next. It lives in the "Next" tab of the Google Sheet, where both bots can see it."""
import gspread

TAB_NAME = "Next"
HEADER = ["Title", "Type", "Chosen by"]


def read(sheet):
    """Returns (title, type, chosen by), or None if there is no next title."""
    try:
        sheet.worksheet(TAB_NAME)
    except gspread.WorksheetNotFound:
        return None
    rows = sheet.values_get(f"{TAB_NAME}!A2:C2").get("values", [])
    if not rows or not rows[0] or not rows[0][0]:
        return None
    return tuple((rows[0] + ["", ""])[:3])


def write(sheet, title, media_type, chooser):
    try:
        sheet.worksheet(TAB_NAME)
    except gspread.WorksheetNotFound:
        sheet.add_worksheet(title=TAB_NAME, rows=2, cols=len(HEADER))
    sheet.values_update(
        f"{TAB_NAME}!A1:C2",
        params={"valueInputOption": "RAW"},
        body={"values": [HEADER, [title, media_type, chooser]]}
    )


def is_discussed(sheet, title):
    """The title is the key of the Discussions tab, so it can only be there once."""
    rows = sheet.values_get("Discussions!A2:A").get("values", [])
    return title.strip().lower() in [str(row[0]).strip().lower() for row in rows if row]
