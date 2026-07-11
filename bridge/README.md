**English** | [Русский](README.ru.md)

# Yandex Music bridge

A local service that logs into your Yandex Music account and serves a
continuous live stream at `http://127.0.0.1:8888/live.mp3` - this URL is
plugged in as an ordinary web radio station in the RadioExt mod for
Cyberpunk 2077.

A regular user doesn't need to install, run, or edit `.env` anything
manually: the built mod (`mod/bin/.../YandexMusicRadio/`) already bundles
its own portable Python and a static ffmpeg build under `runtime/`, and a
small native Red4ext plugin starts the bridge itself when the game loads
(CET Lua mods can't do that, see `init.lua`) - the token and the source
(wave/playlist) are configured directly in the CET overlay, see
`docs/SETUP.md`; it's really just "copy the folder and that's it".

This README is about the `bridge/` source in this repository itself: for
development/debugging, and for anyone who wants to build/configure the
bridge by hand with their own system Python instead of the bundled runtime.

## Setup (for development)

```
cd bridge
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

You'll also need `ffmpeg` on PATH (used to transcode tracks into one
continuous stream) - https://ffmpeg.org/download.html. The built mod uses
its own copy at `runtime/ffmpeg/ffmpeg.exe` and never touches the system
PATH; this only matters when running the source directly.

If you change code in `bridge/src/`, you don't need to manually copy the
changed files into
`mod/bin/x64/plugins/cyber_engine_tweaks/mods/YandexMusicRadio/bridge/src/`
- `scripts/package-vortex.ps1` does this itself on every build (except
`test_client.py`, see below), and then checks that no accidentally
hardcoded local ffmpeg path made it into the copied `stream_server.py`.
That second copy is generated - don't edit it by hand.

## Account token

You can get a token two ways:

1. **From the game** (recommended) - CET overlay -> "Yandex Music Radio"
   tab -> "Get sign-in code", which opens a link and a code to sign in.
   The token is saved automatically; no need to touch `.env`.
2. **Manually**, if you're running the bridge without the game/CET -
   Device Flow directly via the `yandex-music` library (full docs:
   https://ym.marshal.dev/en/main/token.html). From the `bridge` folder
   with the venv active:

   ```python
   from yandex_music import Client

   def on_code(code):
       print(f"Open {code.verification_url} and enter code: {code.user_code}")

   token = Client().device_auth(on_code=on_code)
   print("YANDEX_MUSIC_TOKEN=", token.access_token)
   ```

   Put the resulting `access_token` into `.env` as `YANDEX_MUSIC_TOKEN` -
   a value in `.env` takes priority over a token obtained through the game.

The token grants access to your personal account - keep `.env` and
`state/token.json` (inside the mod's own folder, next to `bridge/`) as
carefully as you would a password, and never publish them.

## Configuration

```
cp .env.example .env
```

Every variable in `.env`, including `QUEUE_SOURCE`/`QUEUE_PLAYLIST_ID`/
`QUEUE_STATION_ID`, is optional - these are only starting values; the
source (wave/playlist, including a specific wave station) and the token
itself can be changed at any time directly in the game.

## Running

Normally you don't need to run this yourself - the native Red4ext plugin
does it when the game starts (see `docs/SETUP.md`). Manually, for debugging:

```
python src/main.py
```

Check it's working:

```
curl http://127.0.0.1:8888/now-playing
```

The stream can also be opened directly in VLC/a browser at
`http://127.0.0.1:8888/live.mp3`, to confirm audio plays continuously and
without errors even before launching the game. Returns `503` until the
bridge is authorized by one of the methods above.

## Test client (without launching the game)

`src/test_client.py` emulates every action available from `init.lua`
(sign-in, switching wave/playlist/a specific wave station via dropdown,
next/previous, pause/resume) through the exact same file-based IPC
(`state/commands/*.json`), plus it can check `/now-playing` and measure the
actual throughput of `/live.mp3`. It is not part of the built mod (not
copied into `mod/.../bridge/src/`, never packaged into the zip) - dev-only.

Run the bridge in one terminal (`python src/main.py`), then the client
itself from the same folder/venv in another:

```
python src/test_client.py          # interactive CLI, type help
python src/test_client.py --ui     # web UI at http://127.0.0.1:8899
```

The web UI has buttons for every action (sign-in, wave/playlist via
dropdowns, next/previous, pause/resume), a live status panel (refreshes
once a second), and an `<audio>` element pointed straight at `/live.mp3` so
you can listen to the stream in the browser without a separate player.
