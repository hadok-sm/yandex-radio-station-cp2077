**English** | [Русский](SETUP.ru.md)

# Installing the Yandex Music Radio mod

## 1. In-game dependencies

Install these first, in this order, via Vortex or manually:

1. [Cyber Engine Tweaks](https://www.nexusmods.com/cyberpunk2077/mods/107)
2. [Red4ext](https://www.nexusmods.com/cyberpunk2077/mods/2380) - required not only
   for RadioExt: this mod's small native plugin (`YandexMusicRadioLauncher`) uses
   Red4ext to start the bridge automatically when the game launches.
3. [RadioExt](https://www.nexusmods.com/cyberpunk2077/mods/4591) - this is what
   actually plays our station through the game's own engine; this project does
   not replace or reinstall it.

Launch the game once and confirm the vanilla radio stations work and there
are no RadioExt-related errors in the CET console before installing this mod.

## 2. Installing Yandex Music Radio

The mod bundles everything it needs: the RadioExt station, the CET overlay
settings, the bridge service with its own embedded Python and ffmpeg (see
`bridge/README.md` for why), and a small native Red4ext plugin that starts
the bridge automatically on launch - no additional manual steps are needed
after installing.

> If the game stops closing cleanly via Steam after installing this mod -
> this is a known suspected effect of that native plugin specifically (see
> `native/README.md`). Workaround: delete the
> `red4ext\plugins\YandexMusicRadioLauncher\` folder and run
> `scripts\install.ps1` once instead - it sets the bridge to autostart via
> Windows, with no relationship to the game's process at all.

Python and ffmpeg are bundled inside the mod packed into `runtime.zip`
rather than as loose files - this keeps Vortex's mod-type detector from
getting confused (loose `.dll` files inside the Python runtime otherwise
mistakenly trigger the Red4Ext installer path, see the troubleshooting
section below). The mod unpacks `runtime.zip` in the background on the
game's first launch after installing - a one-time ~10-15 second pause
before the bridge starts for the first time.

### Via Vortex (recommended)

1. Build the archive (once, from this repository):
   ```
   powershell -File scripts\package-vortex.ps1
   ```
   This produces `dist\MSH_YandexRadioStation-<version>.zip`.
2. In Vortex: "Install From File" -> select this zip -> enable the mod ->
   Deploy.

The archive is already laid out to extract straight into
`<Cyberpunk 2077>\` - Vortex doesn't need to guess anything, there is no
extra wrapper folder. The only `.dll` in the archive
(`YandexMusicRadioLauncher.dll`) sits at the canonical
`red4ext\plugins\YandexMusicRadioLauncher\` path (a sibling of `bin\`, not
inside it) - exactly where Vortex expects it.

### Manually (without Vortex)

Copy the contents of this repository's `mod\` folder on top of
`<Cyberpunk 2077>\`, so that `mod\bin\...` merges with the existing
`<Cyberpunk 2077>\bin\...`, and `mod\red4ext\...` merges with
`<Cyberpunk 2077>\red4ext\...`. Nothing should be replaced - only new files
get added.

The `mod\` folder is about ~130 MB (mostly the bundled Python and ffmpeg for
the bridge) - that's expected, nothing else needs to be downloaded.

## 3. Signing in and setup in-game

1. Launch the game - the bridge starts itself in the background (silently,
   no console window) within the first few seconds of loading.
2. Open the CET overlay and find the "Yandex Music Radio" tab.
3. If not signed in yet - click "Get sign-in code", copy the link with the
   "Copy link" button, open it in your browser manually, and enter the
   code. Within a few seconds the window will show "Connected as ..." -
   with no need to restart the game or the bridge.
4. Choose a source: "My Wave" (an endless personalized feed) or "Playlist",
   which shows a dropdown of your playlists. When the source is a wave, a
   separate dropdown lets you pick a specific station (not just "My Wave")
   - it lists every mood/genre/activity station available to your account.
5. The "<< Previous"/"Next >>" buttons in the same overlay skip the track
   backward and forward. The same actions can be bound to any key: in CET,
   open Settings -> Bindings and look for "Yandex Music: Next Track" /
   "Yandex Music: Previous Track". Once bound, the key is shown directly on
   the in-game HUD next to the track title.
6. Get in a vehicle or open the Pocket Radio, select the "Yandex Music"
   station from the list - audio should start.

## 4. Troubleshooting

- Bridge logs: `bin\x64\...\YandexMusicRadio\state\bridge.log` and
  `bridge.err.log` - right inside the mod's own folder (not
  `%LOCALAPPDATA%`: CET Lua mods are sandboxed to only their own folder, so
  the bridge keeps its state there too, so the overlay tab can read it).
- On the very first launch after installing, the mod's tab may show "Bridge
  not detected" for ~10-15 seconds while it unpacks `runtime.zip`. If it
  hangs much longer:
  - Check that Red4ext actually loaded the plugin: its log
    (`red4ext\logs\`) should have a line mentioning `YandexMusicRadioLauncher`.
  - Check `state\bridge.err.log` inside the mod's folder for an error message.
  - As a last resort, run `scripts\install.ps1` from this repository
    (pass the game path via `-GamePath` if it can't find it automatically):
    it sets the bridge to autostart at Windows logon, as an alternative
    launch method independent of the Red4ext plugin.
- **The "Yandex Music" station isn't in the radio list at all** (not just
  silent) - this isn't a bridge problem, it means RadioExt didn't pick up
  `metadata.json`. Check:
  - RadioExt itself is installed and working (vanilla stations play, no
    `radioExt`-related errors in the CET console on load).
  - The file actually exists at
    `bin\x64\plugins\cyber_engine_tweaks\mods\radioExt\radios\YandexMusic\metadata.json`
    (via Vortex: "Mods" -> right-click the mod -> "Open in File Manager").
  - The CET console (`~`) has no load-time errors mentioning `YandexMusic`
    or `radioExt`.
- If Vortex complains `Red4Ext installer failed to generate any
  instructions!` during install - you're building the archive from an old
  version of this repository (before the fix that moved `red4ext\` to the
  top level and/or before `runtime.zip`); pull the latest version and
  rebuild with `scripts\package-vortex.ps1`.
- Game not closing cleanly via Steam - see the warning in section 2 above.
- `http://127.0.0.1:8888/live.mp3` should open and play in VLC/a browser
  once signed in; a `503` means the bridge isn't authorized yet.
- ffmpeg should never flash a console window on track changes - if it does,
  the bridge version is old (before the `CREATE_NO_WINDOW` fix); rebuild/
  reinstall the mod.

## 5. Updating / removing via Vortex

Updating: reinstall the zip on top (Vortex replaces the files itself). The
token and settings live under `state\` inside the mod's own folder, not in
game files that Vortex overwrites - but if it matters to you, back up
`state\token.json` before reinstalling just in case.

Removing: a standard "Remove" in Vortex takes the mod's files out of the
game; the bridge process itself, if still running, will simply fail to
find its station and exit with an error in its log the next time it tries
to fetch a track - you can just close `pythonw.exe` via Task Manager.
