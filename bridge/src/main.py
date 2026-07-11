import asyncio
import logging
import os
import subprocess
import sys
import webbrowser
from pathlib import Path

# The embeddable Python runtime bundled with the mod uses a ._pth file, which
# (unlike a normal install) does not auto-add the running script's own
# directory to sys.path. Do it explicitly so the sibling src/*.py modules
# below can be imported regardless of which Python runs this.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiohttp import web

import auth_flow
import state_store
from commands import run_command_loop
from config import Config, load_config
from queue_source import QueueManager, list_playlists, list_stations
from stream_server import Broadcaster, build_app, resolve_ffmpeg_path
from yandex_client import connect, to_dict

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stdout,  # basicConfig defaults to stderr, which bridge_launcher.ps1
    # redirects to bridge.err.log - that meant every normal INFO line ("Now
    # playing", "Refilled wave queue", ...) ended up mixed in there, and the
    # intended bridge.log was always basically empty. Now stdout=bridge.log
    # has the full normal activity trail, and bridge.err.log stays reserved
    # for genuine unhandled exceptions/tracebacks (which go to stderr by
    # default regardless of this setting).
)
logger = logging.getLogger(__name__)

STATUS_FILE = "status.json"
STATUS_WRITE_INTERVAL_SECONDS = 1.0

GAME_PROCESS_NAME = "Cyberpunk2077.exe"
GAME_WATCH_INTERVAL_SECONDS = 5.0
GAME_EXIT_GRACE_SECONDS = 10.0


class BridgeApp:
    """Owns the authenticated Yandex client, the active track queue and the
    broadcaster task. Everything here can start empty (unauthenticated) and
    come alive later once a token is available, via .env or the in-game
    device-auth flow."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = None
        self.account_login: str | None = None
        self.queue_manager: QueueManager | None = None
        self.available_playlists: list[dict[str, str]] = []
        self.available_stations: list[dict[str, str]] = []
        self.broadcaster: Broadcaster | None = None
        self._broadcaster_task: asyncio.Task | None = None
        self.last_error: str | None = None
        self.auth_flow = auth_flow.DeviceAuthFlow(on_token=self._authenticate)

    async def start(self) -> None:
        token = self.config.env_token or auth_flow.load_saved_token()
        if token:
            await self._authenticate(token)

    async def _authenticate(self, token: str) -> None:
        try:
            client = await asyncio.to_thread(connect, token)
            playlists = await asyncio.to_thread(list_playlists, client)
            stations = await asyncio.to_thread(list_stations, client)
        except Exception as e:
            logger.exception("Authentication failed")
            self.last_error = f"Authentication failed: {e}"
            return

        self.client = client
        self.account_login = client.me.account.login if client.me else None
        self.available_playlists = playlists
        self.available_stations = stations
        self.queue_manager = QueueManager(
            client, self.config.default_queue_source, self.config.default_playlist_id, self.config.default_station_id
        )
        self.broadcaster = Broadcaster(self.queue_manager, self.config.stream_bitrate_kbps)
        self._broadcaster_task = asyncio.create_task(self.broadcaster.run_forever())
        self.last_error = None
        logger.info("Authenticated as %s", self.account_login)

    # --- commands.CommandHandler protocol ---

    async def start_device_auth(self) -> None:
        if self.client is not None:
            return
        self.auth_flow.start()

    async def cancel_device_auth(self) -> None:
        self.auth_flow.cancel()

    async def logout(self) -> None:
        if self._broadcaster_task is not None:
            self._broadcaster_task.cancel()
            self._broadcaster_task = None
        self.client = None
        self.account_login = None
        self.queue_manager = None
        self.broadcaster = None
        self.available_playlists = []
        self.available_stations = []
        auth_flow.clear_saved_token()
        logger.info("Logged out")

    async def set_queue_source(self, source: str, playlist_id: str | None, station_id: str | None = None) -> None:
        if self.queue_manager is None:
            return
        if (
            self.queue_manager.source == source
            and self.queue_manager.playlist_id == playlist_id
            and self.queue_manager.station_id == station_id
        ):
            # Already on this source - repeated clicks on the same
            # wave/playlist button used to rebuild the queue (discarding its
            # already-fetched tracks) and force a cutover every single time
            # regardless, which under a burst of clicks caused cascading
            # queue refills, stacked-up killed ffmpeg processes and (since
            # rebuilding a playlist queue re-fetches and re-shuffles the same
            # underlying tracks) opened the door for stale entries in
            # Broadcaster._prefetch_cache from an earlier rebuild to get
            # served up again by ID coincidence - i.e. exactly the "wrong
            # song / doesn't match what should be playing" symptom.
            return
        self.queue_manager.switch(source, playlist_id, station_id)
        if self.broadcaster is not None:
            # Cut over to the new source immediately rather than finishing
            # out whatever track from the old source happened to be playing.
            self.broadcaster.request_cutover()

    async def next_track(self) -> None:
        if self.broadcaster is not None:
            # request_cutover() isn't tied to switching source - it just
            # fades the current track out and lets run_forever() call
            # _play_next_track() -> queue_source.next_track() again on
            # whatever queue is already active, i.e. exactly "skip forward".
            self.broadcaster.request_cutover()

    async def previous_track(self) -> None:
        if self.queue_manager is None or self.broadcaster is None:
            return
        if self.queue_manager.previous_track():
            self.broadcaster.request_cutover()

    async def open_url(self, url: str) -> None:
        # webbrowser.open() can block briefly (process spawn, COM on
        # Windows) - run off the event loop so it can't stall the command
        # loop or status writer.
        await asyncio.to_thread(webbrowser.open, url)

    async def pause(self) -> None:
        if self.broadcaster is not None:
            self.broadcaster.request_pause()

    async def resume(self) -> None:
        if self.broadcaster is not None:
            self.broadcaster.request_resume()

    # --- status reporting ---

    def build_status(self) -> dict:
        now_playing = None
        if self.broadcaster is not None and self.broadcaster.current_track is not None:
            now_playing = to_dict(self.broadcaster.current_track)

        return {
            "authorized": self.client is not None,
            "account_login": self.account_login,
            "device_auth": self.auth_flow.pending_info,
            "queue_source": self.queue_manager.source if self.queue_manager else self.config.default_queue_source,
            "playlist_id": self.queue_manager.playlist_id if self.queue_manager else self.config.default_playlist_id,
            "station_id": self.queue_manager.station_id if self.queue_manager else self.config.default_station_id,
            "available_playlists": self.available_playlists,
            "available_stations": self.available_stations,
            "now_playing": now_playing,
            "error": self.last_error or self.auth_flow.error,
        }


async def run_status_writer(app: BridgeApp) -> None:
    while True:
        try:
            state_store.write_json(STATUS_FILE, app.build_status())
        except OSError:
            # A transient lock on status.json (antivirus, an editor, cloud
            # sync, ...) used to take the whole bridge down with it: this
            # runs inside the same asyncio.gather() as the command loop and
            # the game-exit watcher in main(), so one failed write here
            # propagated and killed everything, including playback, over
            # what's ultimately just a once-a-second best-effort status file
            # the in-game UI polls. Skipping this write and trying again next
            # second is a fine outcome; there's no reader waiting on any one
            # specific write succeeding.
            logger.exception("Failed to write %s, will retry next cycle", STATUS_FILE)
        await asyncio.sleep(STATUS_WRITE_INTERVAL_SECONDS)


async def _is_game_running() -> bool:
    proc = await asyncio.create_subprocess_exec(
        "tasklist", "/FI", f"IMAGENAME eq {GAME_PROCESS_NAME}", "/NH",
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    stdout, _ = await proc.communicate()
    return GAME_PROCESS_NAME.lower() in stdout.decode(errors="ignore").lower()


async def watch_game_and_exit_when_closed() -> None:
    """The bridge is meant to run only while the game is open, but it must
    NOT rely on the OS to do this for it (e.g. via Windows Job Object
    inheritance from a process the game spawned) - an earlier version of the
    launch mechanism did exactly that and made Cyberpunk2077.exe hang on
    close via Steam (see native/README.md). Polling independently like this
    has no relationship to the game's process tree at all, so it can't cause
    that: worst case, this loop is simply wrong about whether the game is
    running, never a reason the game itself fails to exit.
    """
    seen_game_running = False
    while True:
        await asyncio.sleep(GAME_WATCH_INTERVAL_SECONDS)
        if await _is_game_running():
            seen_game_running = True
            continue
        if not seen_game_running:
            continue  # bridge can start before the game does; don't exit prematurely

        # Grace period in case this is a quick restart rather than a real close.
        await asyncio.sleep(GAME_EXIT_GRACE_SECONDS)
        if await _is_game_running():
            continue

        logger.info("Game process no longer running, shutting down bridge.")
        os._exit(0)  # noqa: SLF001 - deliberate immediate exit, see docstring


async def main() -> None:
    if resolve_ffmpeg_path() is None:
        raise RuntimeError(
            "ffmpeg not found. Expected it bundled at runtime/ffmpeg/ffmpeg.exe (mod deployment) "
            "or on PATH (development)."
        )

    config = load_config()
    app = BridgeApp(config)
    await app.start()

    http_app = build_app(lambda: app.broadcaster)
    runner = web.AppRunner(http_app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", config.stream_port)
    await site.start()

    logger.info("Yandex Music bridge running: http://127.0.0.1:%d/live.mp3", config.stream_port)
    logger.info("Now-playing endpoint: http://127.0.0.1:%d/now-playing", config.stream_port)
    if not app.build_status()["authorized"]:
        logger.info("Not authenticated yet. Waiting for a device-auth command from the in-game mod.")

    try:
        await asyncio.gather(
            run_status_writer(app),
            run_command_loop(app),
            watch_game_and_exit_when_closed(),
        )
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
