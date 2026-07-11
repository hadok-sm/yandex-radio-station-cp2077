import logging
from dataclasses import dataclass

from yandex_music import Client, Track
from yandex_music.utils.request import Request

logger = logging.getLogger(__name__)

MY_WAVE_STATION_ID = "user:onyourwave"

# The library's own default (5s) is too tight on slower/higher-latency
# connections to Yandex's servers - observed causing frequent TimedOutError
# on both metadata and rotor feedback calls in practice.
REQUEST_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class TrackInfo:
    track: Track
    title: str
    artists: str

    @property
    def display_name(self) -> str:
        return f"{self.artists} - {self.title}" if self.artists else self.title


def connect(token: str) -> Client:
    client = Client(token, request=Request(timeout=REQUEST_TIMEOUT_SECONDS)).init()
    logger.info("Connected to Yandex Music as %s", client.me.account.login if client.me else "unknown")
    return client


def describe(track: Track) -> TrackInfo:
    title = track.title or "Unknown title"
    artists = ", ".join(a.name for a in (track.artists or []) if a.name)
    return TrackInfo(track=track, title=title, artists=artists)


def to_dict(info: TrackInfo) -> dict[str, str]:
    return {"title": info.title, "artists": info.artists, "display_name": info.display_name}


def get_download_url(track: Track) -> str:
    """Direct MP3 URL for a track, preferring the highest available bitrate.

    Yandex's API mixes full-length and short-preview variants in the same
    get_download_info() response (DownloadInfo.preview) - previously we
    picked purely by bitrate, which could land on a preview variant that
    happens to have a competitive bitrate, causing tracks to cut off after
    ~10-30s even on a subscribed account that's entitled to full playback.
    """
    infos = track.get_download_info()
    if not infos:
        raise RuntimeError(f"No download info available for track {track.id}")

    full_infos = [i for i in infos if not i.preview]
    candidates = full_infos or infos
    if not full_infos:
        logger.warning("Track %s: only preview-length audio available, no full-length variant", track.id)

    mp3_infos = [i for i in candidates if i.codec == "mp3"] or candidates
    best = max(mp3_infos, key=lambda i: i.bitrate_in_kbps or 0)
    return best.get_direct_link()
