"""Standalone test client for the bridge - a dev-only tool, not part of the
shipped mod (not copied into mod/.../bridge/src/, not packaged).

Mimics every action the in-game CET mod (init.lua) can trigger, using the
exact same file-based IPC (state/commands/<id>.json, written atomically -
see init.lua's sendCommand) and the exact same status.json the mod reads -
so the bridge can be smoke-tested end to end without ever launching
Cyberpunk 2077. Also does simple HTTP checks against the bridge's own
/now-playing and /live.mp3 endpoints.

Usage: start the bridge separately (`python src/main.py`), then in another
terminal, from this same bridge/src directory with the same venv active:

    python test_client.py           interactive CLI
    python test_client.py --ui      browser UI at http://127.0.0.1:8899
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import aiohttp
from aiohttp import web

import state_store

DEFAULT_PORT = 8888
DEFAULT_UI_PORT = 8899

_command_counter = 0


def send_command(action: str, **extra) -> None:
    """Mirrors init.lua's sendCommand(): one file per command under
    state/commands/, written to a .tmp file and renamed into place so the
    bridge never reads a half-written file - see commands.py/init.lua for
    why a single shared file used to lose commands to a write race."""
    global _command_counter
    _command_counter += 1
    command_id = int(time.time() * 1000) + _command_counter
    command = {"id": command_id, "action": action, **extra}

    commands_dir = state_store.state_dir() / "commands"
    commands_dir.mkdir(parents=True, exist_ok=True)
    final_path = commands_dir / f"{command_id}.json"
    tmp_path = final_path.with_suffix(final_path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(command), encoding="utf-8")
    tmp_path.replace(final_path)
    print(f"-> sent {action} {extra or ''}")


def print_status() -> None:
    status = state_store.read_json("status.json")
    if status is None:
        print("status.json unreadable - is the bridge running?")
        return
    print(json.dumps(status, indent=2, ensure_ascii=False))


async def check_http(port: int) -> None:
    async with aiohttp.ClientSession() as session:
        try:
            async with session.get(
                f"http://127.0.0.1:{port}/now-playing", timeout=aiohttp.ClientTimeout(total=5)
            ) as resp:
                print(f"/now-playing -> {resp.status}: {await resp.json()}")
        except Exception as e:
            print(f"/now-playing failed: {e}")
            return

        try:
            async with session.get(
                f"http://127.0.0.1:{port}/live.mp3", timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                print(f"/live.mp3 -> {resp.status} {resp.headers.get('Content-Type')}")
                if resp.status != 200:
                    return
                total = 0
                start = time.monotonic()
                async for chunk in resp.content.iter_chunked(4096):
                    total += len(chunk)
                    if time.monotonic() - start > 5.0:
                        break
                elapsed = time.monotonic() - start
                rate_kbps = (total * 8 / 1000) / elapsed if elapsed > 0 else 0
                print(f"Read {total} bytes in {elapsed:.1f}s (~{rate_kbps:.0f} kbit/s)")
        except Exception as e:
            print(f"/live.mp3 failed: {e}")


_PAGE_TEMPLATE = """\
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Yandex Music Radio - test client</title>
<style>
  body {{ font-family: sans-serif; max-width: 640px; margin: 2em auto; padding: 0 1em; }}
  h1 {{ font-size: 1.2em; }}
  button {{ padding: 0.4em 0.8em; margin: 0.2em 0.3em 0.2em 0; cursor: pointer; }}
  input[type=text] {{ padding: 0.3em; width: 220px; }}
  #status {{ white-space: pre-wrap; background: #f0f0f0; padding: 0.8em; border-radius: 6px;
             font-family: monospace; font-size: 0.85em; max-height: 260px; overflow: auto; }}
  section {{ margin-bottom: 1.4em; }}
  audio {{ width: 100%; margin-top: 0.5em; }}
  a.verify-link {{ display: inline-block; margin: 0.3em 0; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #1e1e1e; color: #ddd; }}
    #status {{ background: #2a2a2a; }}
    a {{ color: #8ab4f8; }}
  }}
</style>
</head>
<body>
<h1>Yandex Music Radio - bridge test client</h1>

<section>
  <h2>Auth</h2>
  <button onclick="sendCommand('start_device_auth')">Get sign-in code</button>
  <button onclick="sendCommand('cancel_device_auth')">Cancel</button>
  <button onclick="sendCommand('logout')">Log out</button>
  <div id="authExtra"></div>
</section>

<section>
  <h2>Queue source</h2>
  <button onclick="sendCommand('set_queue_source', {{source: 'wave'}})">My Wave (default)</button>
  <br>
  <label>Wave: <select id="stationSelect" onchange="onStationChange()"></select></label>
  <br>
  <label>Playlist: <select id="playlistSelect" onchange="onPlaylistChange()"></select></label>
</section>

<section>
  <h2>Playback</h2>
  <button onclick="sendCommand('previous_track')">&lt;&lt; Previous</button>
  <button onclick="sendCommand('next_track')">Next &gt;&gt;</button>
  <br>
  <button onclick="sendCommand('pause')">Pause (simulate game pause)</button>
  <button onclick="sendCommand('resume')">Resume</button>
  <audio controls src="http://127.0.0.1:{bridge_port}/live.mp3"></audio>
</section>

<section>
  <h2>Status (auto-refreshes)</h2>
  <div id="status">loading...</div>
</section>

<script>
async function sendCommand(action, extra) {{
  await fetch('/command', {{
    method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(Object.assign({{action: action}}, extra || {{}})),
  }});
  refreshStatus();
}}

function onStationChange() {{
  const id = document.getElementById('stationSelect').value;
  if (!id) {{
    sendCommand('set_queue_source', {{source: 'wave'}});
  }} else {{
    sendCommand('set_queue_source', {{source: 'wave', station_id: id}});
  }}
}}

function onPlaylistChange() {{
  const id = document.getElementById('playlistSelect').value;
  if (!id) {{
    return;
  }}
  sendCommand('set_queue_source', {{source: 'playlist', playlist_id: id}});
}}

function escapeHtml(s) {{
  return String(s).replace(/[&<>"']/g, c => ({{'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}})[c]);
}}

function populateSelect(select, items, currentValue, placeholderLabel) {{
  // Rebuilding while the dropdown is focused would yank the current
  // selection out from under the user mid-choice - skip while it's open.
  // (document.activeElement check, not a real "is popup open" check, but
  // good enough for a dev-only tool.)
  if (document.activeElement === select) {{
    return;
  }}
  const options = ['<option value="">' + escapeHtml(placeholderLabel) + '</option>'];
  for (const item of items) {{
    const selected = item.id === currentValue ? ' selected' : '';
    options.push('<option value="' + escapeHtml(item.id) + '"' + selected + '>' + escapeHtml(item.title) + '</option>');
  }}
  select.innerHTML = options.join('');
}}

async function refreshStatus() {{
  let res;
  try {{
    res = await fetch('/status');
  }} catch (e) {{
    document.getElementById('status').textContent = 'bridge unreachable: ' + e;
    return;
  }}
  const data = await res.json();
  document.getElementById('status').textContent = JSON.stringify(data, null, 2);

  const extra = document.getElementById('authExtra');
  if (data && data.device_auth) {{
    extra.innerHTML =
      '<a class="verify-link" target="_blank" href="' + data.device_auth.verification_url + '">' +
      data.device_auth.verification_url + '</a><br>Code: <b>' + data.device_auth.user_code + '</b>';
  }} else {{
    extra.innerHTML = '';
  }}

  populateSelect(
    document.getElementById('stationSelect'), data.available_stations || [], data.station_id, 'My Wave (default)'
  );
  populateSelect(
    document.getElementById('playlistSelect'), data.available_playlists || [], data.playlist_id, 'Select a playlist'
  );
}}

refreshStatus();
setInterval(refreshStatus, 1000);
</script>
</body>
</html>
"""


def build_ui_app(bridge_port: int) -> web.Application:
    app = web.Application()

    async def index(request: web.Request) -> web.Response:
        return web.Response(text=_PAGE_TEMPLATE.format(bridge_port=bridge_port), content_type="text/html")

    async def status(request: web.Request) -> web.Response:
        return web.json_response(state_store.read_json("status.json"))

    async def command(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "invalid JSON body"}, status=400)
        action = payload.pop("action", None)
        if not action:
            return web.json_response({"ok": False, "error": "missing 'action'"}, status=400)
        send_command(action, **payload)
        return web.json_response({"ok": True})

    app.router.add_get("/", index)
    app.router.add_get("/status", status)
    app.router.add_post("/command", command)
    return app


async def run_ui(ui_port: int, bridge_port: int) -> None:
    app = build_ui_app(bridge_port)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", ui_port)
    await site.start()
    print(f"Test client UI running at http://127.0.0.1:{ui_port} (bridge assumed at port {bridge_port})")
    print("Press Ctrl+C to stop.")
    await asyncio.Event().wait()  # run forever until interrupted


HELP = """\
Commands:
  status                      print status.json
  auth                        start device-auth sign-in flow
  cancelauth                  cancel pending device-auth
  logout                      log out
  wave                        switch queue source to "wave"
  playlist <user_id:kind>     switch queue source to a playlist
  pause / resume               simulate a game pause/resume
  open <url>                  ask the bridge to open a URL in the browser
  http [port]                 check /now-playing and /live.mp3 (default 8888)
  help                        show this help
  quit / exit                 quit
"""


async def main() -> None:
    print(f"Yandex Music Radio bridge test client - state dir: {state_store.state_dir()}")
    print(HELP)
    loop = asyncio.get_running_loop()
    while True:
        try:
            line = await loop.run_in_executor(None, input, "> ")
        except EOFError:
            break
        line = line.strip()
        if not line:
            continue
        parts = line.split(maxsplit=1)
        cmd = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if cmd in ("quit", "exit"):
            break
        elif cmd == "help":
            print(HELP)
        elif cmd == "status":
            print_status()
        elif cmd == "auth":
            send_command("start_device_auth")
        elif cmd == "cancelauth":
            send_command("cancel_device_auth")
        elif cmd == "logout":
            send_command("logout")
        elif cmd == "wave":
            send_command("set_queue_source", source="wave")
        elif cmd == "playlist":
            if not arg:
                print("usage: playlist <user_id:kind>")
                continue
            send_command("set_queue_source", source="playlist", playlist_id=arg)
        elif cmd == "pause":
            send_command("pause")
        elif cmd == "resume":
            send_command("resume")
        elif cmd == "open":
            if not arg:
                print("usage: open <url>")
                continue
            send_command("open_url", url=arg)
        elif cmd == "http":
            port = int(arg) if arg else DEFAULT_PORT
            await check_http(port)
        else:
            print(f"unknown command: {cmd!r} (try 'help')")


if __name__ == "__main__":
    try:
        if "--ui" in sys.argv:
            ui_port = DEFAULT_UI_PORT
            bridge_port = DEFAULT_PORT
            args = [a for a in sys.argv[1:] if a != "--ui"]
            if len(args) >= 1:
                ui_port = int(args[0])
            if len(args) >= 2:
                bridge_port = int(args[1])
            asyncio.run(run_ui(ui_port, bridge_port))
        else:
            asyncio.run(main())
    except KeyboardInterrupt:
        pass
