"""The few Telegram calls the Discord bot needs to post the weekly poll.

It has the same methods as the Bot in python-telegram-bot, which doesn't fit next to our old discord.py.
"""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import requests


class TelegramApi:
    def __init__(self, token):
        self.token = token

    def _post(self, method, params):
        try:
            response = requests.post(f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=20)
            answer = response.json()
        except (requests.RequestException, ValueError) as e:
            # The full error has the token in it, so leave that out
            raise RuntimeError(f"Telegram {method} failed: {type(e).__name__}") from None
        if not answer.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {answer.get('description')}")
        return answer["result"]

    async def _call(self, method, **params):
        # Run it on the side, so Discord doesn't wait for Telegram
        return await asyncio.get_event_loop().run_in_executor(None, self._post, method, params)

    @staticmethod
    def _message(data):
        if not data:
            return None
        sender, poll = data.get("from"), data.get("poll")
        return SimpleNamespace(
            message_id=data["message_id"],
            date=datetime.fromtimestamp(data["date"], timezone.utc),
            from_user=SimpleNamespace(id=sender["id"]) if sender else None,
            poll=SimpleNamespace(id=poll["id"], question=poll["question"]) if poll else None
        )

    async def get_me(self):
        return SimpleNamespace(id=(await self._call("getMe"))["id"])

    async def get_chat(self, chat_id):
        chat = await self._call("getChat", chat_id=chat_id)
        return SimpleNamespace(pinned_message=self._message(chat.get("pinned_message")))

    async def send_poll(self, **params):
        return self._message(await self._call("sendPoll", **params))

    async def pin_chat_message(self, **params):
        await self._call("pinChatMessage", **params)

    async def unpin_chat_message(self, **params):
        await self._call("unpinChatMessage", **params)
