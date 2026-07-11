**English** | [Русский](README.ru.md)

# YandexMusicRadioLauncher (native RED4ext plugin)

Tiny native RED4ext plugin whose only job is to launch `bridge_launcher.ps1`
when the game loads, via `CreateProcessW`. It exists because CET Lua mods
are sandboxed and cannot spawn processes or read paths outside their own mod
folder (see `mod/.../YandexMusicRadio/init.lua`) — RED4ext plugins are
native DLLs loaded unsandboxed by the game and can.

Deliberately minimal: only includes the RED4ext.SDK plugin-ABI headers
(`Api/v1/PluginHandle.hpp`, `PluginInfo.hpp`, `EMainReason.hpp`, `Runtime.hpp`,
`Version.hpp`, `Common.hpp`), not the full SDK (RTTI/CName/GameApplication/
etc.) — none of that is needed just to spawn a process on load, and pulling
it in adds a lot of surface area for compile/ABI issues for zero benefit
here. `RED4ext::v1::Sdk` is used as an opaque forward-declared type since the
plugin never dereferences it.

Uses the SDK's documented `*_COMPAT_0` / `*_COMPAT_0_5_0` version constants
on purpose, not the "current" ones — RED4ext.SDK moved to this versioned
`v1` API scheme very recently (see `RED4ext.SDK/CHANGELOG.md`), so plugins
built against `_CURRENT`/plain constants may not load on the RED4ext.dll
version players actually have installed. The compat constants are the SDK's
own documented way to stay loadable by older loaders too.

## Known-risk note

One test session reported `Cyberpunk2077.exe` no longer closing cleanly via
Steam after installing the version of the mod that included this plugin.
Not fully root-caused yet (can't be tested outside a real game+Steam
install), but the leading theory: `LaunchBridge()`'s spawned process
(`bridge_launcher.ps1` → long-running `pythonw.exe`) inherits the game's
Windows Job Object by default (no `CREATE_BREAKAWAY_FROM_JOB`), and Steam
commonly waits for that job's process count to hit zero before considering
the game closed — which never happens since the bridge is meant to keep
running. If this recurs and is confirmed: `scripts/install.ps1` (Windows-logon
startup shortcut, unrelated to the game's process tree) is the fallback
launch method, already built and tested independently of this plugin. A
proper fix here would be passing `CREATE_BREAKAWAY_FROM_JOB` to
`CreateProcessW` (with a fallback for jobs that deny breakaway, which
surfaces as `ERROR_ACCESS_DENIED`) and verifying an actual close-via-Steam
cycle before trusting it again.

## Rebuilding

Requires the RED4ext.SDK headers checked out at `RED4ext.SDK/` next to this
README (not committed here due to size — `git clone --depth 1
https://github.com/WopsS/RED4ext.SDK.git` and copy `include/` in). Built and
tested with MinGW-w64 g++ 15 (`x86_64-w64-mingw32`); MSVC should also work
but hasn't been tried here.

```
g++ -std=c++20 -O2 -shared \
  -I RED4ext.SDK/include \
  YandexMusicRadioLauncher/src/Main.cpp \
  -o YandexMusicRadioLauncher/YandexMusicRadioLauncher.dll \
  -lshlwapi -static -static-libgcc -static-libstdc++
```

`-static -static-libgcc -static-libstdc++` so the DLL doesn't need the
MinGW runtime DLLs to be present wherever it's deployed.

After rebuilding, copy the DLL to
`mod/red4ext/plugins/YandexMusicRadioLauncher/YandexMusicRadioLauncher.dll`
and repackage (`scripts/package-vortex.ps1`).

## Caveat

This has been verified to compile cleanly and export exactly the three
required symbols (`Main`, `Query`, `Supports`, checked with `objdump -p`),
but **not** verified end-to-end in a running game beyond one user's manual
test — see the known-risk note above. If the mod's bridge doesn't
auto-start, check RED4ext's own log (`red4ext/logs/`) for load errors from
`YandexMusicRadioLauncher`, and fall back to `scripts/install.ps1` in the
meantime.
