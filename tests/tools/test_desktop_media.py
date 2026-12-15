"""open_app / play_music / play_youtube / media_control, with the desktop faked."""

from __future__ import annotations

import subprocess

import pytest

from openjarvis.tools import desktop_media as dm

APPS = {
    "com.spotify.Client": {"Name": "Spotify"},
    "org.mozilla.firefox": {"Name": "Firefox", "GenericName": "Web Browser"},
    "org.gnome.Calculator": {"Name": "Calculator"},
    "org.gnome.Ptyxis": {"Name": "Ptyxis", "Keywords": "terminal;shell;"},
    "org.gnome.TextEditor": {"Name": "Text Editor"},
}


@pytest.fixture
def desktop(monkeypatch):
    """Record launched programs and D-Bus calls instead of running them."""
    spawned, calls = [], []
    state = {"players": [], "status": {}}
    monkeypatch.setattr(dm, "_spawn", lambda args: spawned.append(args))
    monkeypatch.setattr(dm, "installed_apps", lambda: APPS)
    monkeypatch.setattr(dm, "mpris_players", lambda: list(state["players"]))
    monkeypatch.setattr(dm, "_playback_status", lambda p: state["status"].get(p, ""))

    def fake_call(player, method, *args):
        calls.append((player, method, args))
        return True

    monkeypatch.setattr(dm, "_mpris_call", fake_call)
    monkeypatch.setattr(dm.time, "sleep", lambda _s: None)
    return spawned, calls, state


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("spotify", "com.spotify.Client"),
        ("Firefox", "org.mozilla.firefox"),
        ("web browser", "org.mozilla.firefox"),
        ("terminal", "org.gnome.Ptyxis"),
        ("text editor", "org.gnome.TextEditor"),
        ("photoshop", ""),
        ("", ""),
    ],
)
def test_find_app(spoken, expected):
    assert dm.find_app(spoken, APPS) == expected


def test_read_entry_skips_hidden_and_non_apps(tmp_path):
    good = tmp_path / "a.desktop"
    good.write_text(
        "[Desktop Entry]\nType=Application\nName=Calc\n[Desktop Action x]\nName=Other\n"
    )
    hidden = tmp_path / "b.desktop"
    hidden.write_text("[Desktop Entry]\nType=Application\nName=B\nNoDisplay=true\n")
    link = tmp_path / "c.desktop"
    link.write_text("[Desktop Entry]\nType=Link\nName=C\n")
    assert dm._read_entry(good)["Name"] == "Calc"
    assert dm._read_entry(hidden) is None and dm._read_entry(link) is None


def test_open_app_launches_with_gtk_launch(desktop):
    spawned, _, _ = desktop
    result = dm.OpenAppTool().execute(name="calculator")
    assert result.success and spawned == [["gtk-launch", "org.gnome.Calculator"]]


def test_open_youtube_opens_website(desktop):
    spawned, _, _ = desktop
    assert dm.OpenAppTool().execute(name="YouTube").success
    assert spawned == [["xdg-open", "https://www.youtube.com"]]


def test_open_unknown_app_fails(desktop):
    assert not dm.OpenAppTool().execute(name="photoshop").success


def test_play_music_plays_track_in_running_spotify(desktop, monkeypatch):
    spawned, calls, state = desktop
    state["players"] = [dm._SPOTIFY_BUS]
    monkeypatch.setattr(dm, "search_spotify_track", lambda q: "6l8GvAyoUZwWDgF1e4822w")
    result = dm.PlayMusicTool().execute(query="Bohemian Rhapsody Queen")
    assert result.success and not spawned
    assert calls == [
        (dm._SPOTIFY_BUS, "OpenUri", ("'spotify:track:6l8GvAyoUZwWDgF1e4822w'",))
    ]


def test_play_music_starts_spotify_first(desktop, monkeypatch):
    spawned, calls, state = desktop
    monkeypatch.setattr(dm, "search_spotify_track", lambda q: "6l8GvAyoUZwWDgF1e4822w")

    def launch(args):
        spawned.append(args)
        state["players"] = [dm._SPOTIFY_BUS]

    monkeypatch.setattr(dm, "_spawn", launch)
    assert dm.PlayMusicTool().execute(query="x").success
    assert spawned == [["gtk-launch", "com.spotify.Client"]] and calls


def test_play_music_falls_back_to_spotify_search(desktop, monkeypatch):
    spawned, calls, state = desktop
    state["players"] = [dm._SPOTIFY_BUS]
    monkeypatch.setattr(dm, "search_spotify_track", lambda q: "")
    result = dm.PlayMusicTool().execute(query="Despacito")
    assert result.success and spawned == [["xdg-open", "spotify:search:Despacito"]]
    assert not calls


def test_play_youtube_opens_video(desktop, monkeypatch):
    spawned, _, _ = desktop
    url = "https://www.youtube.com/watch?v=rFZHOHl-L8A"
    monkeypatch.setattr(dm, "search_youtube", lambda q: (url, "lofi"))
    assert dm.PlayYouTubeTool().execute(query="lofi").success
    assert spawned == [["xdg-open", url]]


def test_youtube_regex_rejects_other_sites():
    assert dm._YOUTUBE_RE.match("https://www.youtube.com/watch?v=rFZHOHl-L8A")
    assert not dm._YOUTUBE_RE.match(
        "https://evil.example/?https://youtube.com/watch?v=x"
    )
    assert dm._clean_title("Song - YouTubeMore junk") == "Song"


def test_media_control_targets_playing_player(desktop):
    _, calls, state = desktop
    firefox = "org.mpris.MediaPlayer2.firefox.instance_1_2"
    state["players"] = [firefox, dm._SPOTIFY_BUS]
    state["status"] = {firefox: "Playing", dm._SPOTIFY_BUS: "Paused"}
    result = dm.MediaControlTool().execute(action="pause")
    assert result.success and calls == [(firefox, "Pause", ())]


def test_media_control_volume_uses_wpctl(desktop, monkeypatch):
    ran = []
    monkeypatch.setattr(dm.shutil, "which", lambda _n: "/usr/bin/wpctl")
    monkeypatch.setattr(
        dm,
        "_run",
        lambda args, timeout=10.0: (
            ran.append(args) or subprocess.CompletedProcess(args, 0)
        ),
    )
    assert dm.MediaControlTool().execute(action="volume_up").success
    assert ran == [["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "10%+"]]


def test_media_control_rejects_unknown_action(desktop):
    assert not dm.MediaControlTool().execute(action="rm -rf").success


def test_media_tools_say_they_cannot_close_apps():
    # "close Spotify" used to reach media_control (stop) or open_app, because
    # both name Spotify and neither said it cannot close an app.
    media = dm.MediaControlTool().spec.description
    opener = dm.OpenAppTool().spec.description
    assert "cannot close" in media and "shell_exec" in media
    assert "cannot close" in opener
