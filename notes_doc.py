"""Adds notes to the shared Google Doc, with one section per title."""
import json
import os

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials

API = "https://docs.googleapis.com/v1/documents"


class NotesDoc:
    def __init__(self, session, doc_id):
        self.session = session
        self.doc_id = doc_id

    @classmethod
    def from_env(cls):
        credentials = Credentials.from_service_account_info(
            json.loads(os.environ["GOOGLE_CREDENTIALS_JSON"]),
            scopes=["https://www.googleapis.com/auth/documents"]
        )
        return cls(AuthorizedSession(credentials), os.environ["NOTES_DOC_ID"])

    def _paragraphs(self):
        """Returns (text, heading ID or None) for each paragraph, and where the document ends."""
        response = self.session.get(f"{API}/{self.doc_id}")
        response.raise_for_status()
        content = response.json()["body"]["content"]
        paragraphs = []
        for part in content:
            if "paragraph" in part:
                elements = part["paragraph"].get("elements", [])
                text = "".join(e.get("textRun", {}).get("content", "") for e in elements).strip()
                paragraphs.append((text, part["paragraph"].get("paragraphStyle", {}).get("headingId")))
        return paragraphs, content[-1]["endIndex"]

    def _append(self, paragraphs):
        """paragraphs: (text, style) in order, added to the end of the document."""
        existing, end = self._paragraphs()
        start = end - 1
        text = "\n" if any(t for t, _ in existing) else ""
        requests = []
        for content, style in paragraphs:
            # Google Docs counts characters in UTF-16
            begin = start + len(text.encode("utf-16-le")) // 2
            text += content + "\n"
            requests.append({"updateParagraphStyle": {
                "range": {"startIndex": begin, "endIndex": start + len(text.encode("utf-16-le")) // 2},
                "paragraphStyle": {"namedStyleType": style},
                "fields": "namedStyleType",
            }})
        response = self.session.post(f"{API}/{self.doc_id}:batchUpdate", json={
            "requests": [{"insertText": {"location": {"index": start}, "text": text}}] + requests
        })
        response.raise_for_status()

    @staticmethod
    def _format(answers):
        paragraphs = []
        for answer in answers:
            paragraphs.append((f"{answer.name}: {answer.score:g}", "HEADING_2"))
            paragraphs.append((answer.notes or "(no notes)", "NORMAL_TEXT"))
        return paragraphs

    def find_section(self, title):
        for text, heading_id in self._paragraphs()[0]:
            if heading_id and text == title:
                return f"https://docs.google.com/document/d/{self.doc_id}/edit#heading={heading_id}"
        return None

    def add_section(self, title, details, answers):
        """Adds a title with everyone's notes, unless it is already there. Returns a link to it."""
        link = self.find_section(title)
        if link is None:
            self._append([(title, "HEADING_1"), (details, "NORMAL_TEXT")] + self._format(answers))
            link = self.find_section(title)
        return link

    def add_answer(self, answer):
        """Adds a late answer to the end, which is the section of the latest title."""
        self._append(self._format([answer]))
