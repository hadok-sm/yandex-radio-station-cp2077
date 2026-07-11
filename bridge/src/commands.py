import asyncio
import json
import logging
from typing import Protocol

import state_store

logger = logging.getLogger(__name__)

COMMANDS_SUBDIR = "commands"
# Worst-case latency between clicking a button in-game and the bridge
# noticing is one full POLL_INTERVAL_SECONDS - at the old 1.0s this alone
# made every action feel sluggish before any actual work even started.
# Reading and json-decoding a handful of small files a few times a second is
# negligible cost, so there's no real reason not to poll fast.
POLL_INTERVAL_SECONDS = 0.15


class CommandHandler(Protocol):
    async def start_device_auth(self) -> None: ...
    async def cancel_device_auth(self) -> None: ...
    async def logout(self) -> None: ...
    async def set_queue_source(self, source: str, playlist_id: str | None, station_id: str | None) -> None: ...
    async def open_url(self, url: str) -> None: ...
    async def pause(self) -> None: ...
    async def resume(self) -> None: ...
    async def next_track(self) -> None: ...
    async def previous_track(self) -> None: ...


def _commands_dir():
    path = state_store.state_dir() / COMMANDS_SUBDIR
    path.mkdir(parents=True, exist_ok=True)
    return path


async def _dispatch(handler: CommandHandler, command: dict) -> None:
    action = command.get("action")
    try:
        if action == "start_device_auth":
            await handler.start_device_auth()
        elif action == "cancel_device_auth":
            await handler.cancel_device_auth()
        elif action == "logout":
            await handler.logout()
        elif action == "set_queue_source":
            await handler.set_queue_source(
                command.get("source", "wave"), command.get("playlist_id"), command.get("station_id")
            )
        elif action == "open_url":
            url = command.get("url")
            if url:
                await handler.open_url(url)
        elif action == "pause":
            await handler.pause()
        elif action == "resume":
            await handler.resume()
        elif action == "next_track":
            await handler.next_track()
        elif action == "previous_track":
            await handler.previous_track()
        else:
            logger.warning("Unknown command action: %s", action)
    except Exception:
        logger.exception("Failed to handle command %s", action)


async def run_command_loop(handler: CommandHandler) -> None:
    """Each command from the CET mod is its own file under state/commands/
    (named by id, written atomically - see init.lua's sendCommand), not a
    single shared slot that gets overwritten. A single-slot file used to let
    two commands issued within the same poll interval (e.g. a quick pause
    immediately followed by a resume) silently clobber each other - the
    second write could land before the first was ever read, permanently
    losing it. Separate files can't collide like that; each one is read
    once and deleted, in id order, regardless of how fast they arrive."""
    while True:
        await asyncio.sleep(POLL_INTERVAL_SECONDS)

        directory = _commands_dir()
        try:
            paths = sorted(directory.glob("*.json"), key=lambda p: p.stem)
        except OSError:
            continue

        for path in paths:
            try:
                command = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                # Corrupt or only partially written (shouldn't happen given
                # the atomic write on the Lua side, but don't retry forever
                # if it does) - drop it and move on.
                command = None

            try:
                path.unlink()
            except OSError:
                pass

            if isinstance(command, dict):
                await _dispatch(handler, command)
