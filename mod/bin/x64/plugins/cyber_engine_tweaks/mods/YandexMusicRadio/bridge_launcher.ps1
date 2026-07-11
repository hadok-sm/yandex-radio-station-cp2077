# Idempotently starts the Yandex Music bridge.
#
# CET mod scripts are sandboxed (no os.execute, io chrooted to the mod's own
# folder) and cannot launch a process themselves, so this can't be invoked
# from init.lua's onInit like a normal companion process. Instead it's
# launched automatically, with no manual step, by the small native RED4ext
# plugin at red4ext/plugins/YandexMusicRadioLauncher/ (see
# native/YandexMusicRadioLauncher in the repo) - RED4ext plugins are native
# DLLs loaded unsandboxed by the game itself and can spawn processes.
#
# Note: an earlier version of this setup was suspected of causing
# Cyberpunk2077.exe to not close properly via Steam (see
# native/README.md for the working theory - possible Windows Job Object
# inheritance by the spawned bridge process). Keep an eye out for that
# symptom; scripts/install.ps1 (Windows-logon startup shortcut, with no
# relationship to the game's process tree) remains available as a fallback
# launch method if it recurs.
#
# Always (re)starts the bridge with whatever code is currently deployed,
# even if a previous instance is still running - Python doesn't hot-reload,
# so silently no-op'ing when a stale process was already alive meant mod
# updates (bugfixes, etc.) never actually took effect until someone noticed
# and manually killed pythonw.exe. Restarting is cheap: the token and
# settings persist to disk, so the new instance picks up right where the
# old one left off after a ~1s reconnect.

$ErrorActionPreference = "SilentlyContinue"

# Guards against two copies of this script running their kill-then-restart
# sequence at the same time (e.g. someone runs it manually right as the
# RED4ext plugin also triggers it on game start). Without this, both can
# pass the "is old PID alive" check before either kills anything, then both
# try to start a new bridge - one wins the port 8888 bind, the other crashes
# with "address already in use" and the game is left with no working radio
# until someone notices. Any instance that can't get the lock within 10s
# just gives up quietly instead of racing.
$mutex = New-Object System.Threading.Mutex($false, "Global\YandexMusicRadioBridgeLauncher")
if (-not $mutex.WaitOne([TimeSpan]::FromSeconds(10))) {
    exit 0
}

try {

# Same folder the CET mod (init.lua) reads/writes state/status.json and
# state/commands/*.json in - it can only see paths inside its own mod
# directory, so this has to live there too, not in LOCALAPPDATA.
$stateDir = Join-Path $PSScriptRoot "state"
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

# Each command from init.lua is its own file here (see commands.py) rather
# than a single shared slot - created up front so a command sent in the
# brief window before the bridge's own first poll (which also ensures this
# exists) can't fail because the directory doesn't exist yet.
New-Item -ItemType Directory -Force -Path (Join-Path $stateDir "commands") | Out-Null

$pidFile = Join-Path $stateDir "bridge.pid"
$logFile = Join-Path $stateDir "bridge.log"
$errLogFile = Join-Path $stateDir "bridge.err.log"

if (Test-Path $pidFile) {
    $existingPid = Get-Content $pidFile -ErrorAction SilentlyContinue
    if ($existingPid) {
        $existingProcess = Get-Process -Id $existingPid -ErrorAction SilentlyContinue
        if ($existingProcess) {
            Stop-Process -Id $existingPid -Force -ErrorAction SilentlyContinue
            $existingProcess.WaitForExit(5000) | Out-Null
        }
    }
}

# Self-contained runtime bundled with the mod - no system Python or ffmpeg
# install required. Shipped as runtime.zip (not a loose runtime/ folder) so
# the mod archive itself contains no top-level .dll files - Vortex's
# Cyberpunk 2077 extension otherwise misdetects any archive containing a
# subfolder with .dll files anywhere in it as a Red4Ext plugin and fails to
# install it. Unpacked here, once, on first run.
$runtimeDir = Join-Path $PSScriptRoot "runtime"
$runtimeZip = Join-Path $PSScriptRoot "runtime.zip"
$bundledPython = Join-Path $runtimeDir "python\pythonw.exe"

if (-not (Test-Path $bundledPython) -and (Test-Path $runtimeZip)) {
    "$(Get-Date -Format o) bridge_launcher: first run, unpacking runtime.zip (~15s)..." |
        Out-File -FilePath $logFile -Append -Encoding utf8
    Expand-Archive -Path $runtimeZip -DestinationPath $runtimeDir -Force
}

# Falls back to a system "python" on PATH if someone stripped runtime.zip
# out of their copy (e.g. building from source).
$bridgeDir = Join-Path $PSScriptRoot "bridge"
$mainScript = Join-Path $bridgeDir "src\main.py"

$python = $bundledPython
if (-not (Test-Path $python)) {
    $systemPython = Get-Command pythonw -ErrorAction SilentlyContinue
    if (-not $systemPython) {
        "$(Get-Date -Format o) bridge_launcher: no bundled runtime at $bundledPython and no system pythonw on PATH" |
            Out-File -FilePath $logFile -Append -Encoding utf8
        exit 1
    }
    $python = $systemPython.Source
}

$process = Start-Process -FilePath $python -ArgumentList "`"$mainScript`"" -WorkingDirectory $bridgeDir `
    -WindowStyle Hidden -RedirectStandardOutput $logFile -RedirectStandardError $errLogFile -PassThru

if ($process) {
    Set-Content -Path $pidFile -Value $process.Id
}

} finally {
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
