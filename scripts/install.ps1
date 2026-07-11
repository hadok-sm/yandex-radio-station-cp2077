# One-time setup for Yandex Music Radio: registers bridge_launcher.ps1 to run
# at Windows logon, and starts it right now so you don't need to log out/in
# before playing.
#
# Why this exists: CET mod scripts are sandboxed and cannot launch external
# processes (no os.execute) or read/write files outside their own mod folder
# (no os.getenv/absolute io paths) - see bridge_launcher.ps1 for details. So
# the bridge can't be auto-started from inside the game the way a native
# plugin could; starting it at Windows logon is the simplest reliable
# alternative that still means it's just running whenever you play, without
# a manual step each session.
#
# Run this once after installing the mod (via Vortex or manually). Safe to
# re-run any time (e.g. after moving the game install).

param(
    [string]$GamePath
)

$ErrorActionPreference = "Stop"

function Find-Launcher {
    param([string]$Hint)

    if ($Hint) {
        $candidate = Join-Path $Hint "bin\x64\plugins\cyber_engine_tweaks\mods\YandexMusicRadio\bridge_launcher.ps1"
        if (Test-Path $candidate) { return $candidate }
        throw "bridge_launcher.ps1 not found under -GamePath '$Hint'. Expected: $candidate"
    }

    # Best-effort: look for a Cyberpunk 2077 install containing this mod on
    # any local drive's common Steam/GOG library locations.
    $commonRoots = @(
        "C:\Program Files (x86)\Steam\steamapps\common\Cyberpunk 2077",
        "C:\Program Files\Steam\steamapps\common\Cyberpunk 2077",
        "C:\GOG Games\Cyberpunk 2077"
    )
    foreach ($drive in (Get-PSDrive -PSProvider FileSystem)) {
        $commonRoots += "$($drive.Root)SteamLibrary\steamapps\common\Cyberpunk 2077"
        $commonRoots += "$($drive.Root)Steam\steamapps\common\Cyberpunk 2077"
    }

    foreach ($root in $commonRoots) {
        $candidate = Join-Path $root "bin\x64\plugins\cyber_engine_tweaks\mods\YandexMusicRadio\bridge_launcher.ps1"
        if (Test-Path $candidate) { return $candidate }
    }

    throw "Could not auto-detect the game install. Re-run with -GamePath 'D:\...\Cyberpunk 2077'."
}

$launcherPath = Find-Launcher -Hint $GamePath
Write-Host "Found bridge_launcher.ps1 at: $launcherPath"

$startupDir = [Environment]::GetFolderPath("Startup")
$shortcutPath = Join-Path $startupDir "YandexMusicRadioBridge.lnk"

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = "powershell.exe"
$shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$launcherPath`""
$shortcut.WorkingDirectory = Split-Path -Parent $launcherPath
$shortcut.Description = "Starts the Yandex Music Radio bridge for Cyberpunk 2077"
$shortcut.Save()

Write-Host "Registered startup shortcut: $shortcutPath"
Write-Host "Starting the bridge now (first run also unpacks its runtime, ~15s)..."

powershell -NoProfile -ExecutionPolicy Bypass -File $launcherPath

Write-Host "Done. The bridge will now also start automatically next time you log into Windows."
