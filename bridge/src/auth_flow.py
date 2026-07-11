import asyncio
import logging
import time
from typing import Awaitable, Callable, Optional

from yandex_music import Client
from yandex_music.exceptions import YandexMusicError

import state_store

logger = logging.getLogger(__name__)

TOKEN_FILE = "token.json"


def load_saved_token() -> Optional[str]:
    data = state_store.read_json(TOKEN_FILE)
    if data and isinstance(data, dict):
        return data.get("access_token")
    return None


def save_token(access_token: str) -> None:
    state_store.write_json(TOKEN_FILE, {"access_token": access_token})


def clear_saved_token() -> None:
    state_store.write_json(TOKEN_FILE, {})


class DeviceAuthFlow:
    """Drives the Yandex OAuth device flow and reports progress into status.json
    so the CET overlay can show a code/link without the bridge needing a UI."""

    def __init__(self, on_token: Callable[[str], Awaitable[None]]) -> None:
        self._on_token = on_token
        self._task: Optional[asyncio.Task] = None
        self._pending_info: Optional[dict] = None
        self._error: Optional[str] = None

    @property
    def pending_info(self) -> Optional[dict]:
        return self._pending_info

    @property
    def error(self) -> Optional[str]:
        return self._error

    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running():
            return
        self._error = None
        self._task = asyncio.create_task(self._run())

    def cancel(self) -> None:
        if self._task is not None:
            self._task.cancel()
        self._task = None
        self._pending_info = None

    async def _run(self) -> None:
        client = Client()
        try:
            code = await asyncio.to_thread(client.request_device_code)
            self._pending_info = {
                "user_code": code.user_code,
                "verification_url": code.verification_url,
            }

            deadline = time.monotonic() + code.expires_in
            while time.monotonic() < deadline:
                await asyncio.sleep(code.interval)
                token = await asyncio.to_thread(client.poll_device_token, code.device_code)
                if token is not None:
                    self._pending_info = None
                    save_token(token.access_token)
                    await self._on_token(token.access_token)
                    return

            self._error = "Device code expired, try again"
        except YandexMusicError as e:
            logger.exception("Device auth failed")
            self._error = str(e)
        except asyncio.CancelledError:
            raise
        finally:
            self._pending_info = None
            self._task = None
