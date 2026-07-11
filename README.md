**English** | [Русский](README.ru.md)

# MSH Yandex Radio Station

A Cyberpunk 2077 mod that streams your Yandex Music account as a live,
continuous in-game radio station - playable in vehicles and on the Pocket
Radio via [RadioExt](https://www.nexusmods.com/cyberpunk2077/mods/4591).
This is a real live audio stream, not a one-time file swap: tracks change,
loop, and can be skipped/switched from inside the game exactly like a real
radio station would.

## How it works

A small local background service (the "bridge") logs into your Yandex Music
account, continuously downloads and transcodes tracks with ffmpeg into one
uninterrupted MP3 stream, and serves it over HTTP on your own machine.
RadioExt is pointed at that local stream and plays it as a station named
"Yandex Music". A [Cyber Engine Tweaks](https://www.nexusmods.com/cyberpunk2077/mods/107)
(CET) Lua mod provides the in-game controls and a small native
[RED4ext](https://www.nexusmods.com/cyberpunk2077/mods/2380) plugin starts
the bridge automatically when the game loads - nothing needs to be run
manually.

## Features

- **Any Yandex Music "wave" (rotor station), not just "My Wave"** - pick
  from every mood/genre/activity station your account has access to, listed
  live from Yandex's own API.
- **Playlists** - loop any of your own playlists instead of a wave.
- **Next / Previous** - skip forward, or step back to the track that played
  before the current one. Previous works even for waves, even though
  Yandex's own recommendation API is one-directional (it never lets you go
  "back") - the mod keeps its own short play history for this.
- **Smooth transitions** - switching source or skipping fades the
  currently-buffered audio out over a couple of seconds instead of cutting
  it off instantly, and the next track is prefetched ahead of time so there
  is no dead air between tracks.
- **Game-synced pause** - playback pauses automatically when the game itself
  pauses (menu, photo mode, tutorial popups), and resumes exactly where it
  left off instead of jumping ahead by however long the game was paused.
- **Hotkeys** - Next/Previous can be bound to any key via CET's own
  Bindings screen; the currently bound keys are shown directly on the
  in-game HUD next to the track title, not just in a settings menu.
- **Fully in-game setup** - signing in uses Yandex's device-code flow
  surfaced directly in the CET overlay (a link and a code to enter in your
  browser); no manual token or config file editing needed for normal use.
- **Self-contained** - the mod bundles its own portable Python runtime and a
  static ffmpeg build; nothing needs to be separately installed on the
  system.

## Requirements

Install, in this order:

1. [Cyber Engine Tweaks](https://www.nexusmods.com/cyberpunk2077/mods/107)
2. [Red4ext](https://www.nexusmods.com/cyberpunk2077/mods/2380)
3. [RadioExt](https://www.nexusmods.com/cyberpunk2077/mods/4591)

Verify the base game's own radio stations work with these installed before
adding this mod.

## Installation

Build the archive from this repository and install it with Vortex:

```
powershell -File scripts\package-vortex.ps1
```

This produces `dist\MSH_YandexRadioStation-<version>.zip` - install it via
Vortex's "Install From File". See [docs/SETUP.md](docs/SETUP.md) /
[docs/SETUP.ru.md](docs/SETUP.ru.md) for the full walkthrough (including a
manual, non-Vortex install path and troubleshooting).

## Project structure

```
bridge/     Python source for the background streaming service (the "bridge")
docs/       Setup and troubleshooting documentation
mod/        The actual installable payload - Vortex/RED4ext/CET expect this
            exact internal layout (bin/x64/..., red4ext/...), so it is not
            reorganized freely. mod/.../YandexMusicRadio/bridge/src/ is a
            deployed copy of bridge/src/, kept in sync automatically by
            scripts/package-vortex.ps1 (not edited by hand)
native/     C++ source for the small RED4ext plugin that auto-starts the
            bridge when the game loads
scripts/    Build (package-vortex.ps1) and alternative-install (install.ps1)
            PowerShell scripts
```

See [bridge/README.md](bridge/README.md) for bridge development setup and
[native/README.md](native/README.md) for rebuilding the native plugin.

## License

MIT - see [LICENSE](LICENSE).
