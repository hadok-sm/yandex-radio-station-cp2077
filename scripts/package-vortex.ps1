# Packages mod/ into a zip that Vortex can install directly for Cyberpunk 2077.
#
# Vortex extracts a mod archive's contents straight into the game root
# (<Cyberpunk 2077>\), preserving whatever internal path structure the zip
# has -- it does NOT strip a wrapping folder the way some other games'
# extensions do. So the zip's top-level entries must already be "bin\...",
# matching <Cyberpunk 2077>\bin\...  That's exactly what mod/ contains, so
# this script zips mod/'s *contents* (not mod/ itself as a wrapper folder).

param(
    [string]$Version = "0.1.0"
)

$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$modDir = Join-Path $repoRoot "mod"
$distDir = Join-Path $repoRoot "dist"
$bridgeSrcDir = Join-Path $repoRoot "bridge\src"
$modBridgeSrcDir = Join-Path $modDir "bin\x64\plugins\cyber_engine_tweaks\mods\YandexMusicRadio\bridge\src"

if (-not (Test-Path $modDir)) {
    throw "mod/ directory not found at $modDir"
}

# The mod ships its own copy of the bridge's Python source (CET's sandboxed
# runtime reads it from inside the mod's own folder, not from bridge/src/ at
# the repo root) - historically kept in sync by hand, which was repeatedly
# forgotten mid-session, shipping stale or locally-hacked code (e.g. a
# developer's own hardcoded ffmpeg path) in built packages. Doing the copy
# here, every time, removes that whole class of mistake.
Write-Host "Syncing $bridgeSrcDir -> $modBridgeSrcDir"
Get-ChildItem -Path $bridgeSrcDir -Filter "*.py" |
    Where-Object { $_.Name -ne "test_client.py" } |
    ForEach-Object { Copy-Item -Path $_.FullName -Destination $modBridgeSrcDir -Force }

# Guards against exactly the mistake above slipping through anyway: a
# developer's own local ffmpeg path (hardcoded into resolve_ffmpeg_path()
# for local debugging, then forgotten) must never end up in a shipped
# package - it would only work on that one machine.
$leakedPaths = Get-ChildItem -Path $modBridgeSrcDir -Filter "*.py" |
    Select-String -Pattern "SteamLibrary" -SimpleMatch
if ($leakedPaths) {
    throw (
        "A hardcoded local path (containing 'SteamLibrary') was found in " +
        "$modBridgeSrcDir after syncing - this looks like a developer's own " +
        "local ffmpeg path left in resolve_ffmpeg_path() for debugging. " +
        "Fix bridge/src/stream_server.py before packaging:`n" +
        ($leakedPaths | ForEach-Object { "  $($_.Path):$($_.LineNumber)" } | Out-String)
    )
}

New-Item -ItemType Directory -Force -Path $distDir | Out-Null
$outFile = Join-Path $distDir "MSH_YandexRadioStation-$Version.zip"

if (Test-Path $outFile) {
    Remove-Item $outFile -Force
}

Write-Host "Packaging $modDir -> $outFile"
Compress-Archive -Path (Join-Path $modDir "*") -DestinationPath $outFile -CompressionLevel Optimal

$sizeMb = "{0:N1}" -f ((Get-Item $outFile).Length / 1MB)
Write-Host "Done: $outFile ($sizeMb MB)"
