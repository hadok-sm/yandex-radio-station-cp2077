import json
import os
import tempfile
from pathlib import Path
from typing import Any


def state_dir() -> Path:
    """State lives inside the mod's own folder (bridge/src/../../state), not
    LOCALAPPDATA: the CET Lua side is sandboxed and can only read/write paths
    relative to its own mod directory, so this has to be reachable from
    there too. See init.lua for the Lua-side counterpart."""
    mod_root = Path(__file__).resolve().parent.parent.parent
    path = mod_root / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(name: str, default: Any = None) -> Any:
    path = state_dir() / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def write_json(name: str, data: Any) -> None:
    """Write JSON atomically (write to temp file + rename) so a concurrent
    reader (the CET Lua mod) never sees a half-written file."""
    directory = state_dir()
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, directory / name)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
