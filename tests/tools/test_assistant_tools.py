"""Herramientas de asistencia: portapapeles, pantalla, clima y temporizadores."""

from __future__ import annotations

import pytest

from openjarvis.tools import assistant_tools
from openjarvis.tools.assistant_tools import (
    CopyToClipboardTool,
    LookAtScreenTool,
    ReadClipboardTool,
    SetTimerTool,
    WeatherTool,
    describe_weather_code,
)


class FakeDesktop:
    is_windows = True

    def __init__(self):
        self.clipboard = ""
        self.alerts: list[tuple[str, str]] = []
        self.screen = b"jpeg-bytes"

    def read_clipboard(self):
        return self.clipboard

    def write_clipboard(self, text):
        self.clipboard = text

    def capture_screen(self):
        return self.screen

    def show_alert(self, title, text):
        self.alerts.append((title, text))


@pytest.fixture
def desktop(monkeypatch):
    fake = FakeDesktop()
    monkeypatch.setattr(assistant_tools, "_desktop", fake)
    return fake


# --- Portapapeles -----------------------------------------------------------


def test_read_clipboard_returns_text(desktop):
    desktop.clipboard = "NullPointerException at Main.java:12"
    result = ReadClipboardTool().execute()
    assert result.success and "NullPointerException" in result.content


def test_read_clipboard_reports_empty(desktop):
    result = ReadClipboardTool().execute()
    assert not result.success


def test_read_clipboard_truncates_long_text(desktop):
    desktop.clipboard = "x" * 50_000
    assert len(ReadClipboardTool().execute().content) < 21_000


def test_copy_to_clipboard(desktop):
    code = "public class Hola {\n  // Comentario en español: ñ, á\n}"
    result = CopyToClipboardTool().execute(text=code)
    assert result.success
    assert desktop.clipboard == code


# --- Pantalla ---------------------------------------------------------------


def test_look_at_screen_sends_capture_and_question(desktop, monkeypatch):
    seen = {}

    def fake_describe(image, question):
        seen["image"], seen["question"] = image, question
        return "Veo un error NullPointerException en la línea 12."

    monkeypatch.setattr(assistant_tools, "_describe_image", fake_describe)
    result = LookAtScreenTool().execute(question="¿qué error tengo?")
    assert result.success
    assert seen == {"image": b"jpeg-bytes", "question": "¿qué error tengo?"}
    assert "NullPointerException" in result.content


def test_look_at_screen_reports_vision_failure(desktop, monkeypatch):
    def broken(image, question):
        raise RuntimeError("sin clave")

    monkeypatch.setattr(assistant_tools, "_describe_image", broken)
    result = LookAtScreenTool().execute(question="¿qué ves?")
    assert not result.success and "sin clave" in result.content


# --- Clima ------------------------------------------------------------------


def test_weather_uses_open_meteo(monkeypatch):
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if "geocoding" in url:
            return {
                "results": [
                    {
                        "name": "Bogotá",
                        "country": "Colombia",
                        "latitude": 4.6,
                        "longitude": -74.08,
                    }
                ]
            }
        return {
            "current": {
                "temperature_2m": 14.2,
                "apparent_temperature": 13.0,
                "weather_code": 61,
                "wind_speed_10m": 9.5,
                "precipitation": 0.4,
            },
            "daily": {
                "time": ["2026-12-06", "2026-12-07"],
                "temperature_2m_max": [19.1, 20.0],
                "temperature_2m_min": [8.2, 9.0],
                "precipitation_probability_max": [70, 30],
                "weather_code": [61, 2],
            },
        }

    monkeypatch.setattr(assistant_tools, "_fetch_json", fake_fetch)
    result = WeatherTool().execute(city="Bogota")
    assert result.success
    assert "Bogotá" in result.content and "14" in result.content
    assert "lluvia" in result.content.lower()
    assert "geocoding-api.open-meteo.com" in calls[0]
    assert "api.open-meteo.com/v1/forecast" in calls[1]


def test_weather_unknown_city(monkeypatch):
    monkeypatch.setattr(assistant_tools, "_fetch_json", lambda url: {"results": []})
    assert not WeatherTool().execute(city="Xyzzyville").success


def test_describe_weather_code():
    assert describe_weather_code(0) == "despejado"
    assert "tormenta" in describe_weather_code(95)
    assert describe_weather_code(999) == "condiciones desconocidas"


# --- Temporizadores ---------------------------------------------------------


def test_set_timer_schedules_an_alert(desktop, monkeypatch):
    scheduled = []
    monkeypatch.setattr(
        assistant_tools,
        "_schedule",
        lambda seconds, fn: scheduled.append((seconds, fn)),
    )
    result = SetTimerTool().execute(minutes=25, label="tomar agua")
    assert result.success
    assert scheduled[0][0] == 25 * 60
    scheduled[0][1]()  # se cumple el tiempo
    assert desktop.alerts == [("Jarvis", "Recordatorio: tomar agua")]


def test_set_timer_rejects_invalid_minutes(desktop):
    assert not SetTimerTool().execute(minutes=0).success
    assert not SetTimerTool().execute(minutes=60 * 24 * 3).success


def test_weather_reports_service_errors(monkeypatch):
    def failing(url):
        raise RuntimeError("429 Too Many Requests")

    monkeypatch.setattr(assistant_tools, "_fetch_json", failing)
    result = WeatherTool().execute(city="Bogota")
    assert not result.success and "429" in result.content
