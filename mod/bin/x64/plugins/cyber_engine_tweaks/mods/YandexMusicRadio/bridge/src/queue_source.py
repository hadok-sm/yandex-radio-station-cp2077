import asyncio
import logging
import random
import time
from typing import Protocol

from yandex_music import Client, Track

from yandex_client import MY_WAVE_STATION_ID, TrackInfo, describe

logger = logging.getLogger(__name__)

# Free-form client identifier the rotor feedback API wants for radioStarted;
# it doesn't appear to be validated against a registered app list, just
# required to be present.
FEEDBACK_FROM = "cyberpunk-2077-yandex-music-radio"


class TrackQueue(Protocol):
    async def next_track(self) -> TrackInfo: ...
    def peek_next(self) -> TrackInfo | None: ...
    async def ensure_pending(self) -> None: ...


class WaveQueue:
    """Endless personalized queue backed by any rotor ("wave") station -
    "Моя волна" by default, but any station id from list_stations() works
    the same way (the feedback/tracks API is generic over the station)."""

    def __init__(self, client: Client, station_id: str = MY_WAVE_STATION_ID) -> None:
        self._client = client
        self._station_id = station_id
        self._pending: list[tuple[Track, str]] = []  # (track, batch_id)
        self._last_track_id: str | None = None
        self._radio_started = False
        # (track, batch_id, monotonic time it started playing) for the track
        # that was just handed out, so the *next* call can report how long it
        # played for via trackFinished.
        self._current: tuple[Track, str, float] | None = None
        # Kicked off in the background as soon as _pending is handed its
        # last track (see below), rather than only starting once next_track()
        # is actually called with nothing left - measured at ~1.3s of dead
        # air on every refill boundary otherwise (a real network round-trip
        # to Yandex).
        self._refill_task: "asyncio.Task[None] | None" = None

    async def ensure_pending(self) -> None:
        """Makes sure peek_next()/next_track() have something to work with,
        without consuming a track - used to warm this queue up as soon as
        it's switched to, so the fetch/refill round-trip overlaps with the
        outgoing track's cutover fade instead of only starting once the fade
        is already done and _play_next_track() calls next_track() cold."""
        if not self._pending:
            if self._refill_task is not None:
                await self._refill_task
            else:
                await self._refill()

    async def next_track(self) -> TrackInfo:
        await self.ensure_pending()
        track, batch_id = self._pending.pop(0)
        self._last_track_id = str(track.id)

        if not self._pending and self._refill_task is None:
            self._refill_task = asyncio.create_task(self._refill())

        started_at = time.monotonic()
        previous = self._current
        self._current = (track, batch_id, started_at)

        def send_feedback() -> None:
            # Per the API's documented flow: a session needs one radioStarted
            # feedback before any trackStarted; then each track transition
            # needs trackFinished for the one ending before trackStarted for
            # the next. Each call is independently best-effort - one failing
            # must not prevent the others from being attempted. The server
            # has consistently rejected every one of these with a
            # BadRequestError("condition is not met") regardless of what's
            # sent - cause still unconfirmed, but confirmed harmless (doesn't
            # affect playback) and not actionable from a stack trace, so this
            # logs a one-line warning instead of the full traceback
            # logger.exception() would otherwise print on every single track.
            if not self._radio_started:
                try:
                    self._client.rotor_station_feedback_radio_started(self._station_id, FEEDBACK_FROM, batch_id)
                except Exception as e:
                    logger.warning("Failed to send radioStarted feedback, continuing anyway: %s", e)
                self._radio_started = True  # only ever try once per queue lifetime

            if previous is not None:
                prev_track, prev_batch_id, prev_started_at = previous
                played_seconds = max(0.0, started_at - prev_started_at)
                try:
                    self._client.rotor_station_feedback_track_finished(
                        self._station_id, prev_track.id, played_seconds, prev_batch_id
                    )
                except Exception as e:
                    logger.warning("Failed to send trackFinished feedback, continuing anyway: %s", e)

            try:
                self._client.rotor_station_feedback_track_started(self._station_id, track.id, batch_id)
            except Exception as e:
                logger.warning("Failed to send trackStarted feedback, continuing anyway: %s", e)

        asyncio.get_running_loop().run_in_executor(None, send_feedback)
        return describe(track)

    def peek_next(self) -> TrackInfo | None:
        """What next_track() would return right now, without consuming it -
        used to prefetch/transcode the upcoming track's audio ahead of time.
        Returns None if nothing is locally available yet (e.g. a refill is
        still in flight) rather than triggering a fetch itself - prefetching
        is opportunistic, not something worth blocking on."""
        if not self._pending:
            return None
        track, _batch_id = self._pending[0]
        return describe(track)

    async def _refill(self) -> None:
        def fetch() -> tuple[list[Track], str]:
            # Per the API's own docs, the chain only reliably advances once feedback
            # for the previous track has been sent; this is best-effort and falls
            # back to fresh (possibly repeating) tracks if the API disagrees.
            result = self._client.rotor_station_tracks(
                self._station_id,
                queue=self._last_track_id,
            )
            if result is None:
                return [], ""
            tracks = [seq.track for seq in result.sequence if seq.track is not None]
            return tracks, result.batch_id

        try:
            tracks, batch_id = await asyncio.to_thread(fetch)
            if not tracks:
                raise RuntimeError("Yandex Music returned an empty wave queue")
            self._pending.extend((track, batch_id) for track in tracks)
            logger.info("Refilled wave queue with %d tracks (batch %s)", len(tracks), batch_id)
        finally:
            # Whether this ran as the background prefetch task or the
            # direct fallback call, clear the reference so the next
            # boundary schedules a fresh prefetch instead of seeing a
            # (by then finished, one way or another) task and skipping it.
            self._refill_task = None


class PlaylistQueue:
    """Endless queue that loops (shuffled) over a fixed playlist."""

    def __init__(self, client: Client, playlist_id: str) -> None:
        self._client = client
        self._playlist_id = playlist_id
        self._pending: list[Track] = []

    async def ensure_pending(self) -> None:
        """See WaveQueue.ensure_pending() - same warm-up purpose."""
        if not self._pending:
            await self._refill()

    async def next_track(self) -> TrackInfo:
        await self.ensure_pending()
        return describe(self._pending.pop(0))

    def peek_next(self) -> TrackInfo | None:
        if not self._pending:
            return None
        return describe(self._pending[0])

    async def _refill(self) -> None:
        user_id, _, kind = self._playlist_id.partition(":")
        if not kind:
            raise RuntimeError(
                f'QUEUE_PLAYLIST_ID "{self._playlist_id}" is invalid, expected "<user_id>:<kind>"'
            )

        def fetch() -> list[Track]:
            playlist = self._client.users_playlists(kind, user_id)
            short_tracks = playlist.tracks or []
            fetched = self._client.tracks([t.id for t in short_tracks])
            return fetched

        tracks = await asyncio.to_thread(fetch)
        if not tracks:
            raise RuntimeError(f"Playlist {self._playlist_id} is empty or not found")
        random.shuffle(tracks)
        self._pending.extend(tracks)
        logger.info("Refilled playlist queue with %d tracks", len(tracks))


def _build_queue(client: Client, source: str, playlist_id: str | None, station_id: str | None) -> TrackQueue:
    if source == "wave":
        return WaveQueue(client, station_id or MY_WAVE_STATION_ID)
    if source == "playlist":
        if not playlist_id:
            raise ValueError("playlist_id is required when source=playlist")
        return PlaylistQueue(client, playlist_id)
    raise ValueError(f"Unknown queue source: {source}")


# How many recently played tracks QueueManager keeps around for
# previous_track() to step back through - just a safety cap against
# unbounded growth over a long session, not a meaningful UX limit (nobody
# is realistically hitting "previous" 20 times in a row).
MAX_HISTORY = 20


class QueueManager:
    """Holds the currently active TrackQueue and allows swapping it at runtime
    (e.g. when the player switches wave <-> playlist from the in-game UI)
    without recreating the Broadcaster that consumes it. Switching only
    takes effect for the *next* track: the one already playing (from
    whichever source was active when it started) is left alone to finish
    naturally (Broadcaster.request_cutover() is what actually interrupts it
    for next/previous/switch - this class only decides what next_track()
    returns next)."""

    def __init__(self, client: Client, source: str, playlist_id: str | None, station_id: str | None = None) -> None:
        self._client = client
        self.source = source
        self.playlist_id = playlist_id
        self.station_id = station_id
        self._inner = _build_queue(client, source, playlist_id, station_id)
        # Tracks actually handed out via next_track(), most recent last -
        # lets previous_track() step backwards even though none of the
        # underlying TrackQueue implementations support rewinding on their
        # own (WaveQueue in particular is one-directional: Yandex's feedback
        # API only ever advances its recommendation chain forward).
        self._history: list[TrackInfo] = []
        # Tracks queued here by previous_track() to be served by the *next*
        # next_track() call, ahead of whatever the underlying queue would
        # otherwise produce.
        self._manual_queue: list[TrackInfo] = []

    async def next_track(self) -> TrackInfo:
        if self._manual_queue:
            track_info = self._manual_queue.pop(0)
        else:
            track_info = await self._inner.next_track()
        self._history.append(track_info)
        if len(self._history) > MAX_HISTORY:
            self._history.pop(0)
        return track_info

    def peek_next(self) -> TrackInfo | None:
        if self._manual_queue:
            return self._manual_queue[0]
        return self._inner.peek_next()

    async def ensure_pending(self) -> None:
        if self._manual_queue:
            return
        await self._inner.ensure_pending()

    def previous_track(self) -> bool:
        """Arranges for the track played just before the current one to be
        served again by the next next_track() call. Returns False if there's
        not enough history to go back to (nothing to do in that case)."""
        if len(self._history) < 2:
            return False
        self._history.pop()  # the current (still "now playing") track
        prev = self._history.pop()  # the one that played immediately before it
        self._manual_queue.insert(0, prev)
        return True

    def switch(self, source: str, playlist_id: str | None, station_id: str | None = None) -> None:
        self.source = source
        self.playlist_id = playlist_id
        self.station_id = station_id
        self._inner = _build_queue(self._client, source, playlist_id, station_id)
        # History from the old source doesn't mean anything against the new
        # one's queue.
        self._history.clear()
        self._manual_queue.clear()
        logger.info(
            "Switched queue source to %s (playlist_id=%s, station_id=%s)", source, playlist_id, station_id
        )


def list_playlists(client: Client) -> list[dict[str, str]]:
    playlists = client.users_playlists_list()
    return [
        {"id": f"{p.uid}:{p.kind}", "title": p.title or f"Playlist {p.kind}"}
        for p in playlists
        if p.uid is not None and p.kind is not None
    ]


def list_stations(client: Client) -> list[dict[str, str]]:
    results = client.rotor_stations_list()
    stations = []
    for result in results:
        station = result.station
        if station is None or station.id is None:
            continue
        stations.append({
            "id": f"{station.id.type}:{station.id.tag}",
            "title": station.name,
        })
    return stations
