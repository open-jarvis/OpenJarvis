"""Open desktop apps and control music and video playback (Linux desktop).

A narrow alternative to ``shell_exec`` for everyday voice requests: these
tools can only launch installed applications, start a song in Spotify or a
video on YouTube, and send play/pause/next/volume commands. Because they
cannot run arbitrary commands they need no confirmation.

Uses what a GNOME desktop already has: ``gtk-launch``, ``xdg-open``,
``gdbus`` (MPRIS media players) and ``wpctl`` (PipeWire volume). Song and
video lookup goes through the ``ddgs`` web search package.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_MPRIS_PREFIX = "org.mpris.MediaPlayer2."
_MPRIS_PATH = "/org/mpris/MediaPlayer2"
_SPOTIFY_BUS = _MPRIS_PREFIX + "spotify"
_SPOTIFY_START_TIMEOUT_S = 25.0
_TRACK_RE = re.compile(r"open\.spotify\.com/(?:intl-[\w-]+/)?track/([A-Za-z0-9]{22})")
_YOUTUBE_RE = re.compile(
    r"^https://(?:www\.|m\.)?(?:youtube\.com/watch\?v=|youtu\.be/)[\w-]{11}"
)
_SEARCH_BACKENDS = ("bing", "google", "auto")
_WEBSITES = {
    "youtube": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com",
}


def _ok(tool: str, content: str, **metadata: Any) -> ToolResult:
    return ToolResult(tool_name=tool, content=content, success=True, metadata=metadata)


def _fail(tool: str, content: str) -> ToolResult:
    return ToolResult(tool_name=tool, content=content, success=False)


def _run(args: List[str], timeout: float = 10.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=False
    )


def _spawn(args: List[str]) -> None:
    """Start a GUI program detached from Jarvis (it keeps running after exit)."""
    subprocess.Popen(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


# ---------------------------------------------------------------------------
# Installed applications (.desktop entries)
# ---------------------------------------------------------------------------


def _application_dirs() -> List[Path]:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    dirs = [data_home, *data_dirs.split(":")]
    dirs += [
        str(Path.home() / ".local/share/flatpak/exports/share"),
        "/var/lib/flatpak/exports/share",
    ]
    seen: List[Path] = []
    for d in dirs:
        path = Path(d) / "applications"
        if d and path.is_dir() and path not in seen:
            seen.append(path)
    return seen


def _read_entry(path: Path) -> Optional[Dict[str, str]]:
    fields: Dict[str, str] = {}
    in_main = False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        line = line.strip()
        if line.startswith("["):
            in_main = line == "[Desktop Entry]"
            continue
        if in_main and "=" in line:
            key, value = line.split("=", 1)
            fields.setdefault(key.strip(), value.strip())
    if fields.get("Type") != "Application" or not fields.get("Name"):
        return None
    if fields.get("NoDisplay", "").lower() == "true":
        return None
    if fields.get("Hidden", "").lower() == "true":
        return None
    return fields


def installed_apps() -> Dict[str, Dict[str, str]]:
    """Desktop id -> entry fields, earlier XDG dirs taking precedence."""
    apps: Dict[str, Dict[str, str]] = {}
    for directory in _application_dirs():
        for path in sorted(directory.glob("*.desktop")):
            desktop_id = path.stem
            if desktop_id in apps:
                continue
            entry = _read_entry(path)
            if entry is not None:
                apps[desktop_id] = entry
    return apps


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def find_app(name: str, apps: Optional[Dict[str, Dict[str, str]]] = None) -> str:
    """Best matching desktop id for a spoken app name, or ``""``."""
    wanted = _norm(name)
    if not wanted:
        return ""
    apps = installed_apps() if apps is None else apps
    ranked: List[Tuple[int, str]] = []
    for desktop_id, entry in apps.items():
        app_name = _norm(entry.get("Name", ""))
        generic = _norm(entry.get("GenericName", ""))
        keywords = [_norm(k) for k in entry.get("Keywords", "").split(";") if k]
        if wanted == app_name:
            rank = 0
        elif app_name.startswith(wanted) or wanted.startswith(app_name):
            rank = 1
        elif wanted in app_name.split() or wanted == _norm(desktop_id.split(".")[-1]):
            rank = 2
        elif wanted == generic or wanted in keywords:
            rank = 3
        else:
            continue
        ranked.append((rank, desktop_id))
    return min(ranked)[1] if ranked else ""


# ---------------------------------------------------------------------------
# MPRIS media players over D-Bus
# ---------------------------------------------------------------------------


def mpris_players() -> List[str]:
    out = _run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.freedesktop.DBus",
            "--object-path",
            "/org/freedesktop/DBus",
            "--method",
            "org.freedesktop.DBus.ListNames",
        ]
    ).stdout
    return sorted(set(re.findall(r"'(org\.mpris\.MediaPlayer2\.[^']+)'", out)))


def _mpris_call(player: str, method: str, *args: str) -> bool:
    result = _run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            player,
            "--object-path",
            _MPRIS_PATH,
            "--method",
            f"org.mpris.MediaPlayer2.Player.{method}",
            *args,
        ]
    )
    return result.returncode == 0


def _playback_status(player: str) -> str:
    out = _run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            player,
            "--object-path",
            _MPRIS_PATH,
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            "org.mpris.MediaPlayer2.Player",
            "PlaybackStatus",
        ]
    ).stdout
    match = re.search(r"'(Playing|Paused|Stopped)'", out)
    return match.group(1) if match else ""


def _active_player() -> str:
    """The playing player if any, else Spotify, else any player."""
    players = mpris_players()
    for player in players:
        if _playback_status(player) == "Playing":
            return player
    if _SPOTIFY_BUS in players:
        return _SPOTIFY_BUS
    return players[0] if players else ""


def _player_label(player: str) -> str:
    return player[len(_MPRIS_PREFIX) :].split(".")[0].capitalize()


# ---------------------------------------------------------------------------
# Search (ddgs)
# ---------------------------------------------------------------------------


def search_spotify_track(query: str) -> str:
    """Spotify track id for a song description, or ``""``."""
    from ddgs import DDGS

    # "auto" picks engines at random and some return opaque redirect links,
    # so ask the engines that return real URLs first.
    for backend in _SEARCH_BACKENDS:
        try:
            results = DDGS().text(
                f"open.spotify.com track {query}", backend=backend, max_results=10
            )
        except Exception:  # noqa: BLE001 — try the next engine
            continue
        for result in results:
            match = _TRACK_RE.search(result.get("href", ""))
            if match:
                return match.group(1)
    return ""


def _clean_title(title: str) -> str:
    return title.split(" - YouTube")[0].strip()[:120]


def search_youtube(query: str) -> Tuple[str, str]:
    """(url, title) of the first YouTube video for a query, or ("", "")."""
    from ddgs import DDGS

    try:
        for result in DDGS().videos(query, max_results=10):
            url = result.get("content", "")
            if _YOUTUBE_RE.match(url):
                return url, _clean_title(result.get("title", ""))
    except Exception:  # noqa: BLE001 — fall back to a text search
        pass
    for backend in _SEARCH_BACKENDS:
        try:
            results = DDGS().text(
                f"youtube.com watch {query}", backend=backend, max_results=10
            )
        except Exception:  # noqa: BLE001
            continue
        for result in results:
            match = _YOUTUBE_RE.match(result.get("href", ""))
            if match:
                return match.group(0), _clean_title(result.get("title", ""))
    return "", ""


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@ToolRegistry.register("open_app")
class OpenAppTool(BaseTool):
    """Launch an installed desktop application by name."""

    tool_id = "open_app"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="open_app",
            description=(
                "Open an installed desktop application by name, e.g. 'Spotify', "
                "'Firefox', 'Files', 'Calculator', 'Settings'. 'YouTube' opens the "
                "YouTube website. To play a specific song use play_music; for a "
                "specific video use play_youtube. It only opens apps; it cannot "
                "close them."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Application name."}
                },
                "required": ["name"],
            },
            category="desktop",
        )

    def execute(self, **params: Any) -> ToolResult:
        name = str(params.get("name", "") or "").strip()
        if not name:
            return _fail(self.tool_id, "Say which application to open.")
        website = _WEBSITES.get(_norm(name))
        if website:
            _spawn(["xdg-open", website])
            return _ok(self.tool_id, f"Opened {website} in the browser.")
        apps = installed_apps()
        desktop_id = find_app(name, apps)
        if not desktop_id:
            return _fail(self.tool_id, f"No installed application matches {name!r}.")
        _spawn(["gtk-launch", desktop_id])
        label = apps[desktop_id].get("Name", desktop_id)
        return _ok(self.tool_id, f"Opened {label}.", desktop_id=desktop_id)


@ToolRegistry.register("play_music")
class PlayMusicTool(BaseTool):
    """Play a song in the Spotify desktop app."""

    tool_id = "play_music"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="play_music",
            description=(
                "Play a song in Spotify. Give the song title and, if known, the "
                "artist, e.g. 'Bohemian Rhapsody Queen'. Starts Spotify if needed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Song and artist."}
                },
                "required": ["query"],
            },
            category="desktop",
            timeout_seconds=60.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        query = str(params.get("query", "") or "").strip()
        if not query:
            return _fail(self.tool_id, "Say which song to play.")
        track_id = search_spotify_track(query)
        if not self._ensure_spotify():
            return _fail(self.tool_id, "Spotify is not installed or did not start.")
        if not track_id:
            _spawn(["xdg-open", f"spotify:search:{quote(query)}"])
            return _ok(
                self.tool_id,
                f"Could not pin down that song; opened a Spotify search for {query!r}.",
            )
        if not _mpris_call(_SPOTIFY_BUS, "OpenUri", f"'spotify:track:{track_id}'"):
            return _fail(self.tool_id, "Spotify did not accept the song.")
        return _ok(self.tool_id, f"Playing {query} on Spotify.", track_id=track_id)

    @staticmethod
    def _ensure_spotify() -> bool:
        if _SPOTIFY_BUS in mpris_players():
            return True
        desktop_id = find_app("spotify")
        if not desktop_id:
            return False
        _spawn(["gtk-launch", desktop_id])
        deadline = time.monotonic() + _SPOTIFY_START_TIMEOUT_S
        while time.monotonic() < deadline:
            time.sleep(1.0)
            if _SPOTIFY_BUS in mpris_players():
                time.sleep(2.0)  # the player accepts commands shortly after
                return True
        return False


@ToolRegistry.register("play_youtube")
class PlayYouTubeTool(BaseTool):
    """Open a YouTube video in the browser."""

    tool_id = "play_youtube"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="play_youtube",
            description=(
                "Find a video on YouTube and open it in the web browser, e.g. "
                "'lofi hip hop radio' or 'Queen Bohemian Rhapsody official video'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "What to watch."}
                },
                "required": ["query"],
            },
            category="desktop",
            timeout_seconds=45.0,
        )

    def execute(self, **params: Any) -> ToolResult:
        query = str(params.get("query", "") or "").strip()
        if not query:
            return _fail(self.tool_id, "Say which video to play.")
        url, title = search_youtube(query)
        if not url:
            url = f"https://www.youtube.com/results?search_query={quote(query)}"
            _spawn(["xdg-open", url])
            return _ok(self.tool_id, f"Opened YouTube search results for {query!r}.")
        _spawn(["xdg-open", url])
        return _ok(self.tool_id, f"Playing {title or query} on YouTube.", url=url)


_PLAYER_ACTIONS = {
    "play": "Play",
    "pause": "Pause",
    "play_pause": "PlayPause",
    "stop": "Stop",
    "next": "Next",
    "previous": "Previous",
}
_VOLUME_ACTIONS = {
    "volume_up": ["set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"],
    "volume_down": ["set-volume", "@DEFAULT_AUDIO_SINK@", "10%-"],
    "mute": ["set-mute", "@DEFAULT_AUDIO_SINK@", "1"],
    "unmute": ["set-mute", "@DEFAULT_AUDIO_SINK@", "0"],
}


@ToolRegistry.register("media_control")
class MediaControlTool(BaseTool):
    """Play/pause/skip the current player and change the system volume."""

    tool_id = "media_control"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="media_control",
            description=(
                "Control what is playing (Spotify, browser video, any media "
                "player) or the system volume. It cannot close or quit an app: "
                "to close one, use shell_exec (pkill)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [*_PLAYER_ACTIONS, *_VOLUME_ACTIONS],
                    }
                },
                "required": ["action"],
            },
            category="desktop",
        )

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action", "") or "").strip().lower()
        if action in _VOLUME_ACTIONS:
            if not shutil.which("wpctl"):
                return _fail(self.tool_id, "wpctl (PipeWire) is not available.")
            result = _run(["wpctl", *_VOLUME_ACTIONS[action]])
            if result.returncode != 0:
                return _fail(self.tool_id, "Could not change the volume.")
            return _ok(self.tool_id, f"Done: {action.replace('_', ' ')}.")
        method = _PLAYER_ACTIONS.get(action)
        if method is None:
            return _fail(self.tool_id, f"Unknown action {action!r}.")
        player = _active_player()
        if not player:
            return _fail(self.tool_id, "No media player is running.")
        if not _mpris_call(player, method):
            return _fail(self.tool_id, f"{_player_label(player)} did not respond.")
        return _ok(
            self.tool_id, f"{_player_label(player)}: {action.replace('_', ' ')}."
        )
