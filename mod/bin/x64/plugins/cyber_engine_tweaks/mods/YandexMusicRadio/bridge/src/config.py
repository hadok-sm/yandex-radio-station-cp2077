import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Config:
    env_token: str | None
    stream_port: int
    default_queue_source: str
    default_playlist_id: str | None
    default_station_id: str | None
    stream_bitrate_kbps: int


def load_config() -> Config:
    env_token = os.environ.get("YANDEX_MUSIC_TOKEN", "").strip() or None

    default_queue_source = os.environ.get("QUEUE_SOURCE", "wave").strip().lower()
    if default_queue_source not in ("wave", "playlist"):
        raise RuntimeError('QUEUE_SOURCE must be "wave" or "playlist"')

    default_playlist_id = os.environ.get("QUEUE_PLAYLIST_ID", "").strip() or None
    if default_queue_source == "playlist" and not default_playlist_id:
        raise RuntimeError("QUEUE_PLAYLIST_ID is required when QUEUE_SOURCE=playlist")

    # None (rather than defaulting here to MY_WAVE_STATION_ID) lets
    # QueueManager/_build_queue apply that default themselves - keeps the
    # "no station picked yet" state distinguishable from "explicitly picked
    # My Wave" if that ever matters, and avoids importing yandex_client here
    # just for the constant.
    default_station_id = os.environ.get("QUEUE_STATION_ID", "").strip() or None

    return Config(
        env_token=env_token,
        stream_port=int(os.environ.get("STREAM_PORT", "8888")),
        default_queue_source=default_queue_source,
        default_playlist_id=default_playlist_id,
        default_station_id=default_station_id,
        stream_bitrate_kbps=int(os.environ.get("STREAM_BITRATE", "192")),
    )
