import asyncio
import collections
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

from aiohttp import web

from queue_source import QueueManager
from yandex_client import TrackInfo, get_download_url, to_dict

logger = logging.getLogger(__name__)

CHUNK_SIZE = 4096
# The read/publish loop paces itself to roughly real-time (see
# PACING_MAX_LEAD_SECONDS below) rather than blasting out data as fast as
# ffmpeg can produce it, so the subscriber queue mainly needs to smooth over
# scheduling jitter, not bank minutes of read-ahead - kept generously sized
# regardless as a cheap safety margin.
SUBSCRIBER_BUFFER_CHUNKS = 1024
# How far ahead of real-time the publish loop is allowed to get before it
# sleeps to let playback catch up. ffmpeg downloads+transcodes faster than
# real-time whenever the network is healthy, so without this cap the whole
# track gets pushed out in a burst of a few seconds. RadioExt consumes this
# like a live radio feed, not a file download - sending it minutes of audio
# in one burst instead of a roughly real-time trickle looks like exactly
# what was confusing it into cutting over to "the next track" every 5-10s
# regardless of how much material was actually sent it. A few seconds of
# allowed lead still absorbs brief hiccups without racing arbitrarily far
# ahead.
PACING_MAX_LEAD_SECONDS = 5.0
MIN_HEALTHY_BYTES = 32 * 1024
FAILURE_BACKOFF_SECONDS = 3
# Real tracks are essentially always longer than this; ffmpeg finishing
# (cleanly or not) before this elapsed is worth logging even though it has
# already produced more than MIN_HEALTHY_BYTES, since the byte-count check
# alone doesn't catch "streamed fine for a while then the server cut it off".
SUSPICIOUSLY_SHORT_SECONDS = 60.0
# Retrying the same track used to be tried here (on the theory that
# mid-stream cutoffs were random connection drops, e.g. over a VPN), but
# real logs showed each retry cutting off at the *same* byte count every
# time - not random at all, so retries just re-published (and the listener
# audibly heard) the same few seconds of intro over and over for no benefit.
# Left at 1 - a single attempt - until the actual deterministic cause of the
# cutoff is understood; the retry plumbing is kept in case that changes.
MAX_ATTEMPTS_PER_TRACK = 1
# get_download_url() does a synchronous network call (via asyncio.to_thread)
# that's only bounded by the yandex-music client's own request timeout
# (yandex_client.REQUEST_TIMEOUT_SECONDS) - which covers slow *responses*,
# but a connection that never completes at all (observed with a flaky
# VPN/proxy) can still hang the underlying call indefinitely. Bounding it
# here too means a track can fail to fetch without silently freezing the
# whole broadcaster with no log line ever explaining why.
DOWNLOAD_URL_TIMEOUT_SECONDS = 20.0
# How long to wait, in the background, for a *forcibly killed* (still
# actively transcoding when e.g. the stall-timeout below cut it short)
# ffmpeg to actually report exit before giving up on it - see the comment at
# the kill()/wait() call site for why this is fire-and-forget rather than
# blocking the next track.
KILLED_PROCESS_REAP_TIMEOUT_SECONDS = 30.0
# Prefetch reads in bigger chunks than the live path (PREFETCH_CHUNK_SIZE vs
# CHUNK_SIZE) since it's not paced to real-time - it's meant to finish and
# free up the ffmpeg process as fast as possible, so fewer/larger reads are
# pure upside here.
PREFETCH_CHUNK_SIZE = 65536
PREFETCH_PROCESS_WAIT_TIMEOUT_SECONDS = 10.0
# Only ever 1 entry in flight in practice (just the next track), but capped
# defensively in case that ever changes rather than growing without bound.
MAX_PREFETCH_CACHE_ENTRIES = 4
# Safety net, not the real fix: the pause-wait below is re-checked on this
# interval rather than waited on unboundedly, and if paused continuously for
# longer than MAX_CONTINUOUS_PAUSE_SECONDS it force-resumes itself with a
# logged error. This exists in case pause/resume delivery has some other bug
# neither of us has found yet - the real fix for the one already found (a
# resume command silently lost to a single-slot IPC file race) is the
# per-command-file queue in commands.py, not this. No legitimate user pause
# should plausibly run this long.
PAUSE_CHECK_INTERVAL_SECONDS = 60.0
MAX_CONTINUOUS_PAUSE_SECONDS = 1800.0
# On cutover (source switch), instead of cutting the old track off instantly,
# the FADE_SECONDS of audio still sitting in _publish_paced()'s delay buffer
# (not yet published/heard) are re-transcoded through ffmpeg's own "afade out"
# filter and published once, fading to silence, before actually moving on - a
# hard instant cut sounded jarring. Note this same value also sets how far
# behind real-time normal (non-cutover) playback runs, since holding back
# FADE_SECONDS of not-yet-heard audio is what makes the fade possible in the
# first place - raising it adds that much baseline live latency everywhere,
# not just at cutover.
FADE_SECONDS = 3.0
FADE_TRANSCODE_TIMEOUT_SECONDS = 10.0
# process.stdout.read() in the live path relies entirely on ffmpeg's own
# -rw_timeout to eventually error/EOF out of a dead connection - if that
# doesn't fire for some reason (a specific protocol/CDN quirk, an ffmpeg
# version difference, anything), this read has no bound of its own and
# would wait forever with nothing to interrupt it. STREAM_STALL_TIMEOUT_SECONDS
# gives it a backstop independent of ffmpeg's own timeout - set a bit above
# -rw_timeout's 15s so ffmpeg gets the first chance to fail on its own (with
# real error output we can log), but this can't wait past it indefinitely
# either way.
STREAM_STALL_TIMEOUT_SECONDS = 25.0


def resolve_ffmpeg_path() -> Optional[str]:
    """Prefer the ffmpeg bundled with the mod (runtime/ffmpeg/ffmpeg.exe, three
    levels up from bridge/src/) so players don't need ffmpeg on PATH. Falls back
    to PATH for development setups where the bridge isn't deployed under a mod
    folder."""
    bundled = Path(__file__).resolve().parent.parent.parent / "runtime" / "ffmpeg" / "ffmpeg.exe"
    if bundled.exists():
        return str(bundled)
    return shutil.which("ffmpeg")


async def _reap_killed_process(process: "asyncio.subprocess.Process", display_name: str) -> None:
    """Waits (in the background, not blocking playback) for a forcibly-killed
    ffmpeg to actually report exit, purely so a genuinely stuck one gets
    logged instead of silently leaking forever."""
    try:
        await asyncio.wait_for(process.wait(), timeout=KILLED_PROCESS_REAP_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        logger.warning(
            "ffmpeg for %s still hadn't exited %.0fs after being killed; giving up waiting on it",
            display_name,
            KILLED_PROCESS_REAP_TIMEOUT_SECONDS,
        )


class Broadcaster:
    """Fan-out of one continuously-produced MP3 byte stream to many HTTP clients,
    like a source feeding an Icecast/Shoutcast mount point."""

    def __init__(self, queue_source: QueueManager, bitrate_kbps: int) -> None:
        self._queue_source = queue_source
        self._bitrate_kbps = bitrate_kbps
        self._subscribers: set[asyncio.Queue[bytes]] = set()
        self.current_track: TrackInfo | None = None
        self._ffmpeg_path = resolve_ffmpeg_path()
        if self._ffmpeg_path is None:
            raise RuntimeError(
                "ffmpeg not found (neither bundled under runtime/ffmpeg/ nor on PATH)"
            )
        # track_id -> fully-transcoded mp3 bytes, for the track speculatively
        # prefetched while the current one plays - see
        # _start_prefetch()/_prefetch_track(). Consumed (popped) by
        # _take_prefetched() the moment that track is actually about to
        # play; a dict (rather than a single slot) so it degrades cleanly if
        # this ever needs to hold more than one entry again.
        self._prefetch_cache: dict[str, bytes] = {}
        self._prefetch_next_task: asyncio.Task[None] | None = None
        # Set while a game pause is in effect (see request_pause/request_resume).
        # The publish loop blocks on this rather than continuing to read/pace
        # chunks, so nothing is lost or skipped ahead - the same track just
        # picks back up exactly where it left off once resumed.
        self._paused = False
        self._pause_resume_event = asyncio.Event()
        self._pause_resume_event.set()  # not paused by default
        self._pause_started_at: Optional[float] = None
        # How much of the *current* track's playback has been spent paused -
        # reset per-track in _play_next_track. Subtracted from wall-clock
        # elapsed time in the pacing math, so a long pause doesn't look like
        # "we're way behind schedule" and cause a burst of audio on resume.
        self._paused_seconds_this_track = 0.0
        # Set by request_cutover() to cut the currently-playing track short -
        # only ever triggered by switching queue source (wave <-> playlist),
        # not exposed as a general skip/next/previous feature. Checked
        # inside the read loop in _publish_paced rather than just killing
        # ffmpeg from the outside, so the loop can tell "cut short on
        # purpose" apart from "cut short because something broke".
        self._cutover_event = asyncio.Event()
        self._cutover_seq = 0

    def request_cutover(self) -> None:
        # Bumped on every request, independent of _cutover_event (which is
        # just a bool) - lets an in-flight _publish_fade_out() from an
        # *earlier* switch notice it's been superseded by an even newer one
        # and stop publishing immediately, instead of continuing to push out
        # (now-stale) fade audio for another ~FADE_SECONDS while a second
        # switch arriving mid-fade clears the subscriber backlog out from
        # under it - which otherwise cut the fade off abruptly partway
        # through and could interleave with the next fade's own output.
        self._cutover_seq += 1
        self._cutover_event.set()
        self._clear_subscriber_backlog()
        # Anything cached here was prefetched against whatever the queue
        # source's peek_next() looked like *before* this switch - now stale.
        # Left in place, a stale entry could get served up later by pure ID
        # coincidence (e.g. rebuilding a playlist queue re-fetches and
        # re-shuffles the very same underlying tracks, so a track cached
        # from an earlier, already-abandoned switch attempt can resurface as
        # "the next track" again) - exactly the "plays a track that doesn't
        # match what should be next" symptom. _warm_new_source() below
        # repopulates a fresh, correct entry for the *actual* new source
        # right after this.
        self._prefetch_cache.clear()
        # Cancelled here, synchronously, rather than later inside
        # _warm_new_source() after awaiting ensure_pending() (which can take
        # a while, e.g. a real network refill) - any task still running at
        # that point is for the *old* source's next track, and left running
        # that long it could still finish and call _cache_prefetched() well
        # after the clear() above, right back into the stale-entry trap that
        # was just cleared out.
        if self._prefetch_next_task is not None and not self._prefetch_next_task.done():
            self._prefetch_next_task.cancel()
        # The queue was already switch()'d to the new source by the caller
        # before this runs, but a freshly-switched source has nothing in its
        # own queue yet - without this, _play_next_track() would only start
        # refilling the queue, resolving a download URL and spawning ffmpeg
        # *after* the cutover fade finishes, stacking that whole cold-start
        # latency on top of the fade instead of overlapping it.
        asyncio.create_task(self._warm_new_source())

    async def _warm_new_source(self) -> None:
        try:
            await asyncio.wait_for(self._queue_source.ensure_pending(), timeout=DOWNLOAD_URL_TIMEOUT_SECONDS)
        except Exception:
            logger.warning("Couldn't warm up the new queue source ahead of cutover, falling back to a cold start")
            return
        self._prefetch_next_task = asyncio.create_task(
            self._prefetch_track(self._queue_source.peek_next, "next")
        )

    def _clear_subscriber_backlog(self) -> None:
        """Drops whatever's already sitting in each subscriber's queue.

        The queue can hold several seconds of already-published (but not yet
        read by the game) audio at a time (see SUBSCRIBER_BUFFER_CHUNKS/
        PACING_MAX_LEAD_SECONDS) - without this, a source switch looked
        instant on the server side while the game kept audibly playing
        whatever old-track audio was still sitting in that backlog for
        several more seconds before the new track's audio ever reached it."""
        for q in list(self._subscribers):
            while True:
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break

    def request_pause(self) -> None:
        if self._paused:
            return
        self._paused = True
        self._pause_started_at = time.monotonic()
        self._pause_resume_event.clear()
        logger.info("Paused (game paused)")

    def request_resume(self) -> None:
        if not self._paused:
            return
        self._paused = False
        if self._pause_started_at is not None:
            self._paused_seconds_this_track += time.monotonic() - self._pause_started_at
            self._pause_started_at = None
        self._pause_resume_event.set()
        logger.info("Resumed (game unpaused)")

    def subscribe(self) -> "asyncio.Queue[bytes]":
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=SUBSCRIBER_BUFFER_CHUNKS)
        self._subscribers.add(q)
        logger.info("Client connected, %d listener(s)", len(self._subscribers))
        return q

    def unsubscribe(self, q: "asyncio.Queue[bytes]") -> None:
        self._subscribers.discard(q)
        logger.info("Client disconnected, %d listener(s)", len(self._subscribers))

    def _publish(self, chunk: bytes) -> None:
        for q in list(self._subscribers):
            if q.full():
                # Slow/momentarily-stalled client (e.g. a game hitch): drop the
                # oldest buffered chunk to make room rather than dropping the
                # client entirely. Losing the connection meant it would never
                # receive audio again until something reconnected it - from
                # the player's side that looked like the stream just hanging.
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(chunk)

    async def run_forever(self) -> None:
        while True:
            try:
                await self._play_next_track()
            except Exception:
                logger.exception("Error while streaming a track, retrying shortly")
                await asyncio.sleep(3)

    async def _play_next_track(self) -> None:
        track_info = await self._queue_source.next_track()
        self.current_track = track_info
        logger.info("Now playing: %s", track_info.display_name)
        # Clear any cutover that arrived while we were fetching/between
        # tracks - it's already served its purpose (getting us to this
        # track); a stale set event here would otherwise cut this brand new
        # track off instantly.
        self._cutover_event.clear()
        # Belt-and-suspenders: request_cutover() already clears this, but a
        # chunk or two of the old track can still slip into the queue in the
        # brief window between that call and the publish loop actually
        # noticing it - clearing again right before this track's own audio
        # starts guarantees none of it lingers.
        self._clear_subscriber_backlog()
        self._paused_seconds_this_track = 0.0

        prefetched = self._take_prefetched(track_info)

        # Started here, before playing this track - not after - so the
        # background fetch+transcode for what's coming up next overlaps
        # with this track's *entire* playback instead of only starting once
        # this one already ended (an earlier bug: starting it at the end
        # meant prefetching never actually got a head start on anything).
        self._start_prefetch()

        if prefetched is not None:
            logger.info("Playing %s from prefetched audio (%d bytes)", track_info.display_name, len(prefetched))
            await self._stream_prefetched(track_info, prefetched)
        else:
            healthy = False
            for attempt in range(1, MAX_ATTEMPTS_PER_TRACK + 1):
                healthy = await self._stream_track_once(track_info, attempt)
                if healthy:
                    break
            if not healthy:
                logger.error(
                    "Giving up on %s after %d attempts, moving to the next track",
                    track_info.display_name,
                    MAX_ATTEMPTS_PER_TRACK,
                )

    def _take_prefetched(self, track_info: TrackInfo) -> Optional[bytes]:
        """Returns and removes the prefetched audio for track_info if it was
        prefetched, else None - falls back to a normal live fetch (e.g. the
        queue source was switched to something else in the meantime)."""
        return self._prefetch_cache.pop(str(track_info.track.id), None)

    def _cache_prefetched(self, track_id: str, data: bytes) -> None:
        self._prefetch_cache[track_id] = data
        while len(self._prefetch_cache) > MAX_PREFETCH_CACHE_ENTRIES:
            oldest_id = next(iter(self._prefetch_cache))
            self._prefetch_cache.pop(oldest_id)

    def _start_prefetch(self) -> None:
        if self._prefetch_next_task is None or self._prefetch_next_task.done():
            self._prefetch_next_task = asyncio.create_task(
                self._prefetch_track(self._queue_source.peek_next, "next")
            )

    async def _prefetch_track(self, peek: Callable[[], Optional[TrackInfo]], label: str) -> None:
        """Downloads and fully transcodes whatever peek() says is coming up
        in that direction, as fast as ffmpeg can go (not paced to real-time -
        unlike the live path, nobody's listening to this yet), and caches the
        complete result keyed by track id. Best-effort throughout: any
        failure here just means that track falls back to the normal
        live-fetch path when its turn comes, exactly as if prefetching
        didn't exist."""
        peeked = peek()
        if peeked is None:
            return  # nothing locally known yet (e.g. a refill is still in flight)
        if str(peeked.track.id) in self._prefetch_cache:
            return  # already have it

        try:
            url = await asyncio.wait_for(
                asyncio.to_thread(get_download_url, peeked.track),
                timeout=DOWNLOAD_URL_TIMEOUT_SECONDS,
            )
        except Exception:
            logger.warning("Prefetch (%s): couldn't get a download URL for %s", label, peeked.display_name)
            return

        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-loglevel", "error",
            "-rw_timeout", "15000000",  # microseconds; see the live path for why
            "-i", url,
            "-vn",
            "-acodec", "libmp3lame",
            "-b:a", f"{self._bitrate_kbps}k",
            "-f", "mp3",
            "-",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert process.stdout is not None
        chunks: list[bytes] = []
        try:
            while True:
                # Same unbounded-read risk as the live path (see
                # STREAM_STALL_TIMEOUT_SECONDS there) - this one being stuck
                # wouldn't freeze the radio itself since it's a background
                # task, but _start_prefetch()'s "don't start a second one
                # while one's in flight" guard means a permanently-stuck
                # prefetch would silently disable prefetching forever.
                try:
                    chunk = await asyncio.wait_for(
                        process.stdout.read(PREFETCH_CHUNK_SIZE), timeout=STREAM_STALL_TIMEOUT_SECONDS
                    )
                except asyncio.TimeoutError:
                    logger.warning(
                        "Prefetch (%s): no data for %s for %.0fs - giving up on it",
                        label,
                        peeked.display_name,
                        STREAM_STALL_TIMEOUT_SECONDS,
                    )
                    break
                if not chunk:
                    break
                chunks.append(chunk)
        except Exception:
            logger.exception("Prefetch (%s): error reading ffmpeg output for %s", label, peeked.display_name)
            if process.returncode is None:
                process.kill()
            return
        finally:
            if process.returncode is None:
                process.kill()
            try:
                await asyncio.wait_for(process.wait(), timeout=PREFETCH_PROCESS_WAIT_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning(
                    "Prefetch (%s): ffmpeg for %s did not exit within %.0fs of finishing",
                    label,
                    peeked.display_name,
                    PREFETCH_PROCESS_WAIT_TIMEOUT_SECONDS,
                )

        data = b"".join(chunks)
        if len(data) < MIN_HEALTHY_BYTES:
            logger.warning(
                "Prefetch (%s): %s produced only %d bytes, discarding (will fall back to a live fetch)",
                label,
                peeked.display_name,
                len(data),
            )
            return

        self._cache_prefetched(str(peeked.track.id), data)
        logger.info("Prefetched (%s) %s (%d bytes)", label, peeked.display_name, len(data))

    async def _publish_paced(self, chunks: "asyncio.streams.StreamReader | list[bytes]", chunk_size: int) -> tuple[int, bool]:
        """Publishes chunks (either read live from an ffmpeg StreamReader, or
        replayed from an already-fully-transcoded prefetched buffer) at
        roughly real-time pace - see PACING_MAX_LEAD_SECONDS - checking for a
        cutover request (source switch) between each. Returns
        (bytes_published, cutover)."""
        bytes_published = 0
        start_time = time.monotonic()
        byte_rate = self._bitrate_kbps * 1000 / 8  # bytes/sec at our fixed output bitrate
        # Chunks are held here for up to FADE_SECONDS before actually being
        # published (self._publish()), instead of being published the instant
        # they're read. This delays the live edge of the stream by up to
        # FADE_SECONDS, but it means that on a cutover, the bytes still sitting
        # here have NOT been heard yet - they can be faded and published once,
        # instead of (as an earlier version of this did) re-publishing bytes
        # that had already gone out to listeners, which made the last
        # FADE_SECONDS of the old track audibly repeat right before the fade.
        # _publish_fade_out() applies afade=t=out:st=0 to whatever it's given,
        # which fades from full volume at the *start* of that clip down to
        # silence at the end, so this buffer needs to be exactly the fade
        # duration, not padded - anything extra would play at full volume
        # before the fade started.
        pending: "collections.deque[bytes]" = collections.deque()
        pending_bytes = 0
        pending_max_bytes = int(byte_rate * FADE_SECONDS)
        bytes_read = 0  # gates pacing - kept separate from bytes_published, which lags behind by the delay buffer

        def flush_ready() -> None:
            """Publishes chunks that have sat in pending longer than the fade
            window, i.e. everything above pending_max_bytes."""
            nonlocal bytes_published, pending_bytes
            while pending_bytes > pending_max_bytes:
                oldest = pending.popleft()
                pending_bytes -= len(oldest)
                bytes_published += len(oldest)
                self._publish(oldest)

        def flush_all() -> None:
            """Publishes everything still buffered, unmodified - used when the
            stream ends on its own (EOF/stall), where there's no fade, just a
            normal continuation into the next track."""
            nonlocal bytes_published, pending_bytes
            while pending:
                oldest = pending.popleft()
                pending_bytes -= len(oldest)
                bytes_published += len(oldest)
                self._publish(oldest)

        async def pace_or_cutover(cutover_task: "asyncio.Task[bool]") -> bool:
            """Sleeps to keep pacing on schedule, racing against cutover_task.
            Returns True if a cutover fired while sleeping."""
            target_elapsed = bytes_read / byte_rate
            actual_elapsed = (time.monotonic() - start_time) - self._paused_seconds_this_track
            lead = target_elapsed - actual_elapsed
            if lead <= PACING_MAX_LEAD_SECONDS:
                return False
            sleep_task: asyncio.Task[None] = asyncio.ensure_future(asyncio.sleep(lead - PACING_MAX_LEAD_SECONDS))
            done, _ = await asyncio.wait({sleep_task, cutover_task}, return_when=asyncio.FIRST_COMPLETED)
            if cutover_task in done:
                sleep_task.cancel()
                return True
            return False

        if isinstance(chunks, list):
            data = b"".join(chunks)
            positions = list(range(0, len(data), chunk_size)) or [0]

            async def read_next(_i: list[int] = [0]) -> bytes:
                if _i[0] >= len(positions):
                    return b""
                start = positions[_i[0]]
                _i[0] += 1
                return data[start : start + chunk_size]
        else:
            reader = chunks

            async def read_next() -> bytes:
                return await reader.read(chunk_size)

        # Raced against each read and each pacing sleep so a cutover request
        # (source switch) interrupts playback immediately instead of waiting
        # for the current chunk or pacing delay to finish on its own.
        cutover_task: asyncio.Task[bool] = asyncio.ensure_future(self._cutover_event.wait())
        try:
            while True:
                if self._paused:
                    # Deliberately don't read/publish anything while paused -
                    # for the live ffmpeg path this also means its stdout
                    # pipe fills up and it naturally blocks producing more,
                    # so nothing is lost, just delayed. Still races against
                    # cutover so a source switch works even while paused.
                    #
                    # Bounded rather than an unbounded wait() so a resume
                    # that never arrives (see MAX_CONTINUOUS_PAUSE_SECONDS
                    # above) can't freeze the whole radio forever with no
                    # way to recover - the same class of silent-hang bug
                    # already found and fixed a few times elsewhere in this
                    # file.
                    pause_wait: asyncio.Task[bool] = asyncio.ensure_future(self._pause_resume_event.wait())
                    done, _ = await asyncio.wait(
                        {pause_wait, cutover_task}, timeout=PAUSE_CHECK_INTERVAL_SECONDS, return_when=asyncio.FIRST_COMPLETED
                    )
                    if cutover_task in done:
                        pause_wait.cancel()
                        await self._publish_fade_out(bytes(b"".join(pending)), self._cutover_seq)
                        return bytes_published, True
                    if pause_wait not in done:
                        pause_wait.cancel()
                        if (
                            self._pause_started_at is not None
                            and time.monotonic() - self._pause_started_at > MAX_CONTINUOUS_PAUSE_SECONDS
                        ):
                            logger.error(
                                "Paused for over %.0f minutes with no resume - forcing resume as a "
                                "safety net (this points to a bug in pause/resume delivery, not a "
                                "real user pause)",
                                MAX_CONTINUOUS_PAUSE_SECONDS / 60,
                            )
                            self.request_resume()
                    continue  # resumed (or a timeout/forced-resume check) - loop back and re-check

                read_task: asyncio.Task[bytes] = asyncio.ensure_future(read_next())
                done, _ = await asyncio.wait(
                    {read_task, cutover_task}, timeout=STREAM_STALL_TIMEOUT_SECONDS, return_when=asyncio.FIRST_COMPLETED
                )
                if cutover_task in done:
                    read_task.cancel()
                    await self._publish_fade_out(bytes(b"".join(pending)), self._cutover_seq)
                    return bytes_published, True
                if read_task not in done:
                    # Neither a chunk nor a cutover within
                    # STREAM_STALL_TIMEOUT_SECONDS - ffmpeg's own -rw_timeout
                    # should have already errored/EOF'd out of a dead
                    # connection well before this, but evidently didn't.
                    # Treated the same as any other failed attempt (not a
                    # cutover) so the normal diagnostics/backoff in the
                    # caller run and playback can recover.
                    read_task.cancel()
                    logger.error(
                        "No data received for %.0fs - treating the stream as stalled and giving up on it",
                        STREAM_STALL_TIMEOUT_SECONDS,
                    )
                    flush_all()
                    return bytes_published, False
                chunk = read_task.result()
                if not chunk:
                    flush_all()
                    return bytes_published, False
                bytes_read += len(chunk)
                pending.append(chunk)
                pending_bytes += len(chunk)
                flush_ready()

                # Paused time is excluded here (see _paused_seconds_this_track)
                # so a long pause doesn't look like "way behind schedule" and
                # cause a burst of audio to catch up once resumed.
                if await pace_or_cutover(cutover_task):
                    await self._publish_fade_out(bytes(b"".join(pending)), self._cutover_seq)
                    return bytes_published, True
        finally:
            if not cutover_task.done():
                cutover_task.cancel()

    async def _publish_fade_out(self, tail_mp3: bytes, cutover_seq: int) -> None:
        """Re-transcodes the not-yet-published tail still sitting in
        _publish_paced()'s delay buffer through ffmpeg's own "afade out"
        filter and publishes the result, paced like normal playback, so a
        cutover fades to silence over FADE_SECONDS instead of cutting off
        instantly. Best-effort: any failure here just skips the fade (falls
        back to the old instant-cut behavior) rather than blocking the
        switch.

        cutover_seq is the value of self._cutover_seq at the moment this
        particular cutover was noticed - if another (newer) switch happens
        while this fade is still playing out, self._cutover_seq will have
        moved on by the time we check it below, and this fade bails out
        immediately rather than continuing to publish audio for a switch
        that's no longer current. Without this, a second switch arriving
        mid-fade cleared the subscriber backlog out from under this fade's
        still-in-flight output (cutting it off abruptly) and/or its
        remaining audio could interleave with the next fade's, since neither
        fade otherwise had any way to know it had been superseded."""
        if not tail_mp3:
            return

        try:
            process = await asyncio.create_subprocess_exec(
                self._ffmpeg_path,
                "-loglevel", "error",
                "-f", "mp3",
                "-i", "pipe:0",
                "-af", f"afade=t=out:st=0:d={FADE_SECONDS}",
                "-acodec", "libmp3lame",
                "-b:a", f"{self._bitrate_kbps}k",
                "-f", "mp3",
                "-",
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            faded, stderr = await asyncio.wait_for(
                process.communicate(input=tail_mp3), timeout=FADE_TRANSCODE_TIMEOUT_SECONDS
            )
        except Exception:
            logger.exception("Fade-out transcode failed, cutting over without a fade")
            return

        if process.returncode != 0 or not faded:
            logger.warning(
                "Fade-out transcode produced no audio (exit code %s): %s",
                process.returncode,
                stderr.decode(errors="replace").strip() if stderr else "",
            )
            return

        if cutover_seq != self._cutover_seq:
            # Superseded by a newer switch while this fade was transcoding -
            # publishing any of it now would either fight with the newer
            # fade for the subscriber queue or just be audio for a track
            # nobody asked for anymore.
            return

        # A plain paced publish, not a recursive _publish_paced() call: the
        # same _cutover_event that just triggered this fade is still set at
        # this point (it isn't cleared until the *next* track starts), so
        # reusing _publish_paced here would see it as already-cutover and
        # return instantly without playing any of the fade at all.
        byte_rate = self._bitrate_kbps * 1000 / 8
        start_time = time.monotonic()
        bytes_published = 0
        for i in range(0, len(faded), CHUNK_SIZE):
            if cutover_seq != self._cutover_seq:
                # Another switch arrived while this fade was mid-playback -
                # stop immediately rather than keep pushing stale audio into
                # a subscriber queue the newer switch just cleared.
                return
            chunk = faded[i : i + CHUNK_SIZE]
            bytes_published += len(chunk)
            self._publish(chunk)
            target_elapsed = bytes_published / byte_rate
            lead = target_elapsed - (time.monotonic() - start_time)
            if lead > 0:
                await asyncio.sleep(lead)

    async def _stream_prefetched(self, track_info: TrackInfo, data: bytes) -> None:
        bytes_published, cutover = await self._publish_paced([data], CHUNK_SIZE)
        if cutover:
            logger.info("Cut %s short (queue source switched)", track_info.display_name)
        else:
            logger.info(
                "Finished playing prefetched %s (%d bytes)", track_info.display_name, bytes_published
            )

    async def _stream_track_once(self, track_info: TrackInfo, attempt: int) -> bool:
        """Streams one track through ffmpeg once. Returns True if it played
        in full (or at least long enough not to look like a truncated/failed
        attempt), False if the caller should retry."""
        # Logged before each step (not just on failure) so that if something
        # ever hangs here again despite the timeouts below, the last log line
        # pinpoints exactly which step it was stuck on instead of leaving a
        # multi-step gap with nothing to go on.
        logger.info("Fetching stream URL for %s", track_info.display_name)
        try:
            url = await asyncio.wait_for(
                asyncio.to_thread(get_download_url, track_info.track),
                timeout=DOWNLOAD_URL_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            # The underlying thread itself can't be forcibly stopped and may
            # keep running in the background, but giving up on *waiting* for
            # it here is what matters: without this bound, a connection that
            # hangs instead of erroring (seen over flaky VPN/proxy setups)
            # would silently freeze the whole broadcaster on this one track
            # forever, with no log line ever explaining why.
            logger.error(
                "Timed out getting a download URL for %s after %.0fs",
                track_info.display_name,
                DOWNLOAD_URL_TIMEOUT_SECONDS,
            )
            await asyncio.sleep(FAILURE_BACKOFF_SECONDS)
            return False

        logger.info("Starting ffmpeg for %s", track_info.display_name)
        # Re-encode every track to a fixed mp3 bitrate/format so consecutive
        # tracks concatenate cleanly into one continuous stream.
        process = await asyncio.create_subprocess_exec(
            self._ffmpeg_path,
            "-loglevel", "error",
            # -reconnect/-reconnect_at_eof etc. were tried here to make
            # ffmpeg resume mid-stream after a connection reset, but
            # resuming didn't reliably resync cleanly with the decoder and
            # produced an audible glitch/click at the seam - worse than just
            # ending the attempt cleanly and letting the app-level logic
            # below move on. -rw_timeout alone still protects against ffmpeg
            # hanging forever on a truly dead connection.
            "-rw_timeout", "15000000",  # microseconds
            "-i", url,
            "-vn",
            "-acodec", "libmp3lame",
            "-b:a", f"{self._bitrate_kbps}k",
            "-f", "mp3",
            "-",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert process.stdout is not None
        start_time = time.monotonic()
        bytes_published, cutover = await self._publish_paced(process.stdout, CHUNK_SIZE)

        if process.returncode is None:
            # Still running - either a cutover (source switch) or the
            # stall-timeout above cut this one short deliberately. Confirmed
            # by testing: killing a still actively-transcoding ffmpeg (as
            # opposed to one that's already at/near EOF) can make
            # Process.wait() take several seconds to report the exit on
            # Windows - waiting for it *here* would delay the next track by
            # that same amount for no benefit, since there's nothing useful
            # to do with the exit status of a process we're asking to die
            # anyway. A background task logs it if it's ever genuinely
            # stuck instead.
            process.kill()
            asyncio.create_task(_reap_killed_process(process, track_info.display_name))
        else:
            # The natural-completion path: ffmpeg already exited on its own,
            # so this should return almost instantly - still bounded, just
            # in case, so a surprise hang here can't silently freeze the
            # whole radio either.
            try:
                await asyncio.wait_for(process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning(
                    "ffmpeg for %s did not exit within 5s of finishing; "
                    "moving on without waiting further",
                    track_info.display_name,
                )

        if cutover:
            logger.info("Cut %s short (queue source switched)", track_info.display_name)
            return True

        elapsed_seconds = time.monotonic() - start_time
        # bytes_published is post-transcode output at our fixed target
        # bitrate, so this converts it to how much audio *content* that
        # represents - which can be very different from elapsed_seconds:
        # ffmpeg downloads+transcodes faster than real-time on a healthy
        # connection, so e.g. 8s of wall-clock time can easily correspond to
        # several minutes of audio, or (if something is actually wrong) to
        # far less. Logging both is what actually tells them apart.
        audio_seconds = bytes_published / (self._bitrate_kbps * 1000 / 8)

        # ffmpeg can exit almost instantly (bad/expired direct link, network
        # blip, CDN rejecting the request, ...) without raising a Python
        # exception - previously this silently moved on to the next track
        # with no delay and nothing logged, which looked like "tracks keep
        # changing on their own" with no visible error anywhere.
        if bytes_published < MIN_HEALTHY_BYTES:
            stderr = b""
            if process.stderr is not None:
                stderr = await process.stderr.read()
            logger.error(
                "Attempt %d/%d: ffmpeg produced almost no audio for %s "
                "(exit code %s, %d bytes ~= %.1fs of audio, %.1fs wall-clock): %s",
                attempt,
                MAX_ATTEMPTS_PER_TRACK,
                track_info.display_name,
                process.returncode,
                bytes_published,
                audio_seconds,
                elapsed_seconds,
                stderr.decode(errors="replace").strip(),
            )
            await asyncio.sleep(FAILURE_BACKOFF_SECONDS)
            return False
        elif process.returncode != 0 or audio_seconds < SUSPICIOUSLY_SHORT_SECONDS:
            # Checking audio_seconds here, not elapsed_seconds: ffmpeg running
            # for only a few wall-clock seconds does NOT mean it only produced
            # a few seconds of audio (a healthy connection downloads+transcodes
            # much faster than real-time) - comparing wall-clock time against
            # this threshold was a bug that could both under- and
            # over-report truncated tracks.
            #
            # Produced a reasonable amount of audio, so not caught above, but
            # still ended with less than a full track - this is the "plays
            # part of the track then moves on with no visible error" case.
            # Logged as a warning, not an error, since audio did mostly play;
            # no backoff, since this isn't necessarily a broken loop the way
            # the near-zero-bytes case is.
            stderr = b""
            if process.stderr is not None:
                stderr = await process.stderr.read()
            logger.warning(
                "Attempt %d/%d: ffmpeg for %s ended with %d bytes ~= %.1fs of audio "
                "(%.1fs wall-clock, exit code %s): %s",
                attempt,
                MAX_ATTEMPTS_PER_TRACK,
                track_info.display_name,
                bytes_published,
                audio_seconds,
                elapsed_seconds,
                process.returncode,
                stderr.decode(errors="replace").strip(),
            )
            return False

        return True


def build_app(get_broadcaster: Callable[[], Optional[Broadcaster]]) -> web.Application:
    """get_broadcaster is called on every request rather than a Broadcaster being
    passed directly, because the active Broadcaster can be replaced at runtime
    (login/logout, no server restart needed)."""
    app = web.Application()

    async def live_stream(request: web.Request) -> web.StreamResponse:
        broadcaster = get_broadcaster()
        if broadcaster is None:
            return web.Response(status=503, text="Not authenticated yet")

        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "audio/mpeg",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
            },
        )
        await response.prepare(request)

        q = broadcaster.subscribe()
        try:
            while True:
                chunk = await q.get()
                await response.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            # ConnectionResetError is a subtype of ConnectionError, but aiohttp's
            # own drain() sometimes re-raises the underlying OS error as a plain
            # ConnectionError instead - catching only the narrower subclass let
            # normal client disconnects (game closing / switching stations) leak
            # out as noisy tracebacks in aiohttp's own request-handling logger.
            pass
        finally:
            broadcaster.unsubscribe(q)
        return response

    async def now_playing(request: web.Request) -> web.Response:
        broadcaster = get_broadcaster()
        track = broadcaster.current_track if broadcaster else None
        if track is None:
            return web.json_response({"playing": False})
        return web.json_response({"playing": True, **to_dict(track)})

    app.router.add_get("/live.mp3", live_stream)
    app.router.add_get("/now-playing", now_playing)
    return app
