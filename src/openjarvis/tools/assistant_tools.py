"""Herramientas de asistencia: portapapeles, pantalla, clima y temporizadores.

Todas son gratuitas: el clima viene de Open-Meteo (sin clave) y la vista de la
pantalla la analiza el mismo Gemini que hace de cerebro.
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List
from urllib.parse import quote_plus, urlencode

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_MAX_CLIPBOARD_CHARS = 20_000
_VISION_FALLBACK_MODEL = "gemini-3.1-flash-lite-preview"
_MAX_TIMER_MINUTES = 24 * 60
_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_MB_ICONINFORMATION = 0x40
_MB_SYSTEMMODAL = 0x1000
_MB_TOPMOST = 0x40000

# Captura de toda la pantalla con .NET (viene con Windows; no requiere instalar nada).
# SetProcessDPIAware evita que con escalado (125 %, 150 %) salga recortada.
_CAPTURE_SCRIPT = r"""
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
Add-Type @'
using System.Runtime.InteropServices;
public class Dpi {
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
}
'@
[Dpi]::SetProcessDPIAware() | Out-Null
$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
$bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height
$graphics = [System.Drawing.Graphics]::FromImage($bitmap)
$graphics.CopyFromScreen($bounds.Left, $bounds.Top, 0, 0, $bitmap.Size)
$bitmap.Save($env:JARVIS_CAPTURE_PATH, [System.Drawing.Imaging.ImageFormat]::Jpeg)
$graphics.Dispose(); $bitmap.Dispose()
"""


class _WindowsDesktop:
    """Operaciones reales de Windows (portapapeles, captura y avisos)."""

    is_windows = os.name == "nt"

    @staticmethod
    def _clipboard_api():
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        # Tipos explícitos: en 64 bits los handles no caben en un int de C.
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.GetClipboardData.restype = wintypes.HANDLE
        user32.GetClipboardData.argtypes = [wintypes.UINT]
        user32.SetClipboardData.restype = wintypes.HANDLE
        user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        return ctypes, user32, kernel32

    def read_clipboard(self) -> str:
        ctypes, user32, kernel32 = self._clipboard_api()
        if not user32.OpenClipboard(None):
            raise OSError("El portapapeles está ocupado por otra aplicación.")
        try:
            handle = user32.GetClipboardData(_CF_UNICODETEXT)
            if not handle:
                return ""
            pointer = kernel32.GlobalLock(handle)
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            user32.CloseClipboard()

    def write_clipboard(self, text: str) -> None:
        ctypes, user32, kernel32 = self._clipboard_api()
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(data))
        pointer = kernel32.GlobalLock(handle)
        ctypes.memmove(pointer, data, len(data))
        kernel32.GlobalUnlock(handle)
        if not user32.OpenClipboard(None):
            raise OSError("El portapapeles está ocupado por otra aplicación.")
        try:
            user32.EmptyClipboard()
            # Si funciona, Windows se queda con la memoria: no hay que liberarla.
            if not user32.SetClipboardData(_CF_UNICODETEXT, handle):
                raise OSError("Windows no aceptó el texto en el portapapeles.")
        finally:
            user32.CloseClipboard()

    def capture_screen(self) -> bytes:
        handle, path = tempfile.mkstemp(suffix=".jpg")
        os.close(handle)
        try:
            subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    _CAPTURE_SCRIPT,
                ],
                env={**os.environ, "JARVIS_CAPTURE_PATH": path},
                capture_output=True,
                timeout=20,
                check=True,
            )
            with open(path, "rb") as image:
                return image.read()
        finally:
            os.remove(path)

    def show_alert(self, title: str, text: str) -> None:
        import ctypes
        import winsound  # type: ignore[import-not-found]

        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        flags = _MB_ICONINFORMATION | _MB_SYSTEMMODAL | _MB_TOPMOST
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)  # type: ignore[attr-defined]


_desktop: Any = _WindowsDesktop()


def _schedule(seconds: float, callback: Callable[[], None]) -> None:
    """Ejecuta ``callback`` pasado el tiempo, sin bloquear al servidor."""
    timer = threading.Timer(seconds, callback)
    timer.daemon = True
    timer.start()


def _fetch_json(url: str) -> Dict[str, Any]:
    import httpx

    response = httpx.get(url, timeout=10)
    response.raise_for_status()
    return response.json()


def _describe_image(image: bytes, question: str) -> str:
    """Pregunta a Gemini (API compatible con OpenAI) qué se ve en la imagen."""
    import openai

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError("Falta la clave de Gemini (GEMINI_API_KEY).")
    from openjarvis.core.config import load_config
    from openjarvis.engine.cloud import _GEMINI_OPENAI_BASE_URL

    configured = load_config().intelligence.default_model or ""
    # La visión va siempre a Gemini, aunque el cerebro configurado sea un modelo local.
    model = configured if "gemini" in configured else _VISION_FALLBACK_MODEL
    client = openai.OpenAI(api_key=key, base_url=_GEMINI_OPENAI_BASE_URL, timeout=60)
    encoded = base64.b64encode(image).decode("ascii")
    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "Esta es una captura de la pantalla del usuario. "
                            "Responde en español, con precisión y sin inventar: "
                            f"{question}"
                        ),
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
                    },
                ],
            }
        ],
    )
    return response.choices[0].message.content or ""


def _result(tool: str, content: str, success: bool = True) -> ToolResult:
    return ToolResult(tool_name=tool, content=content, success=success)


def _windows_only(tool: str) -> ToolResult | None:
    if _desktop.is_windows:
        return None
    return _result(
        tool, "Esta acción solo está disponible cuando Jarvis corre en Windows.", False
    )


@ToolRegistry.register("read_clipboard")
class ReadClipboardTool(BaseTool):
    """Lee el texto que el usuario copió (código, errores, enunciados)."""

    tool_id = "read_clipboard"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="read_clipboard",
            description=(
                "Read the text the user copied (Ctrl+C). Use it when they say "
                "'lo que copié', 'este código', 'este error' or ask you to explain, "
                "fix or review something they copied."
            ),
            parameters={"type": "object", "properties": {}},
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        if (blocked := _windows_only("read_clipboard")) is not None:
            return blocked
        text = _desktop.read_clipboard().strip()
        if not text:
            return _result(
                "read_clipboard", "El portapapeles está vacío o no tiene texto.", False
            )
        if len(text) > _MAX_CLIPBOARD_CHARS:
            text = text[:_MAX_CLIPBOARD_CHARS] + "\n[... recortado ...]"
        return _result("read_clipboard", text)


@ToolRegistry.register("copy_to_clipboard")
class CopyToClipboardTool(BaseTool):
    """Deja un texto (por ejemplo, código) listo para pegar con Ctrl+V."""

    tool_id = "copy_to_clipboard"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="copy_to_clipboard",
            description=(
                "Copy text to the user's clipboard so they can paste it with Ctrl+V. "
                "Use it for code you write for them, commands or any text to paste."
            ),
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "Exact text"}},
                "required": ["text"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        if (blocked := _windows_only("copy_to_clipboard")) is not None:
            return blocked
        text = str(params.get("text", ""))
        if not text.strip():
            return _result("copy_to_clipboard", "No hay texto para copiar.", False)
        _desktop.write_clipboard(text)
        return _result(
            "copy_to_clipboard", "Copiado. El usuario puede pegarlo con Ctrl+V."
        )


@ToolRegistry.register("look_at_screen")
class LookAtScreenTool(BaseTool):
    """Captura la pantalla y responde una pregunta sobre lo que se ve."""

    tool_id = "look_at_screen"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="look_at_screen",
            description=(
                "Take a screenshot of the user's screen and answer a question about it "
                "(errors in their code editor or terminal, what a page shows, "
                "a diagram, an exercise). Use it when they say 'mira mi pantalla', "
                "'qué ves', 'este error' without having copied it."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "What to find out from the screen, in Spanish",
                    }
                },
                "required": ["question"],
            },
            category="assistant",
            timeout_seconds=90,
        )

    def execute(self, **params: Any) -> ToolResult:
        if (blocked := _windows_only("look_at_screen")) is not None:
            return blocked
        question = str(params.get("question") or "Describe lo que hay en la pantalla.")
        try:
            answer = _describe_image(_desktop.capture_screen(), question)
        except Exception as exc:
            return _result(
                "look_at_screen", f"No pude analizar la pantalla: {exc}", False
            )
        return _result("look_at_screen", answer)


_WEATHER_CODES = {
    0: "despejado",
    1: "mayormente despejado",
    2: "parcialmente nublado",
    3: "nublado",
    45: "con niebla",
    48: "con niebla",
    51: "llovizna ligera",
    53: "llovizna",
    55: "llovizna intensa",
    61: "lluvia ligera",
    63: "lluvia",
    65: "lluvia fuerte",
    66: "lluvia helada",
    67: "lluvia helada fuerte",
    71: "nevada ligera",
    73: "nevada",
    75: "nevada fuerte",
    80: "chubascos",
    81: "chubascos fuertes",
    82: "chubascos violentos",
    95: "tormenta eléctrica",
    96: "tormenta con granizo",
    99: "tormenta con granizo fuerte",
}


_CURRENT_FIELDS = (
    "temperature_2m",
    "apparent_temperature",
    "weather_code",
    "wind_speed_10m",
    "precipitation",
)
_DAILY_FIELDS = (
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "precipitation_probability_max",
)


def describe_weather_code(code: int) -> str:
    """Texto en español de un código de clima WMO (el que usa Open-Meteo)."""
    return _WEATHER_CODES.get(int(code), "condiciones desconocidas")


@ToolRegistry.register("weather")
class WeatherTool(BaseTool):
    """Clima actual y de los próximos días, gratis y sin clave (Open-Meteo)."""

    tool_id = "weather"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="weather",
            description=(
                "Current weather and the next days' forecast for a city. Free, no API "
                "key needed. Default city: Bogotá."
            ),
            parameters={
                "type": "object",
                "properties": {"city": {"type": "string", "description": "City name"}},
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        try:
            return self._weather(str(params.get("city") or "Bogotá").strip())
        except Exception as exc:
            # Red caída o límite del servicio gratuito: se informa sin romper la charla.
            return _result(
                "weather", f"El servicio del clima no respondió: {exc}", False
            )

    def _weather(self, city: str) -> ToolResult:
        geo = _fetch_json(
            "https://geocoding-api.open-meteo.com/v1/search"
            f"?name={quote_plus(city)}&count=1&language=es&format=json"
        )
        places = geo.get("results") or []
        if not places:
            return _result("weather", f"No encontré la ciudad '{city}'.", False)
        place = places[0]
        query = urlencode(
            {
                "latitude": place["latitude"],
                "longitude": place["longitude"],
                "current": ",".join(_CURRENT_FIELDS),
                "daily": ",".join(_DAILY_FIELDS),
                "timezone": "auto",
                "forecast_days": 3,
            }
        )
        forecast = _fetch_json(f"https://api.open-meteo.com/v1/forecast?{query}")
        now = forecast["current"]
        sky = describe_weather_code(now["weather_code"])
        lines = [
            f"{place['name']}, {place.get('country', '')}: "
            f"ahora {now['temperature_2m']:.0f} °C "
            f"(sensación {now['apparent_temperature']:.0f} °C), {sky}, "
            f"viento {now['wind_speed_10m']:.0f} km/h."
        ]
        daily = forecast["daily"]
        for i, day in enumerate(daily["time"]):
            lines.append(
                f"{day}: {describe_weather_code(daily['weather_code'][i])}, "
                f"entre {daily['temperature_2m_min'][i]:.0f} y "
                f"{daily['temperature_2m_max'][i]:.0f} °C, "
                f"{daily['precipitation_probability_max'][i]}% de probabilidad "
                "de lluvia."
            )
        return _result("weather", "\n".join(lines))


@ToolRegistry.register("set_timer")
class SetTimerTool(BaseTool):
    """Temporizador o recordatorio: avisa con un sonido y una ventana en pantalla."""

    tool_id = "set_timer"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="set_timer",
            description=(
                "Set a timer or reminder that pops up on the PC with a sound after the "
                "given minutes (e.g. 'recuérdame en 25 minutos tomar agua'). "
                "Up to 24 hours."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "minutes": {"type": "number", "description": "Minutes from now"},
                    "label": {"type": "string", "description": "What to remind"},
                },
                "required": ["minutes"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        if (blocked := _windows_only("set_timer")) is not None:
            return blocked
        try:
            minutes = float(params.get("minutes", 0))
        except (TypeError, ValueError):
            minutes = 0
        if not 0 < minutes <= _MAX_TIMER_MINUTES:
            return _result(
                "set_timer", "Los minutos deben estar entre 1 y 1440.", False
            )
        label = str(params.get("label") or "se cumplió el tiempo").strip()
        _schedule(
            minutes * 60,
            lambda: _desktop.show_alert("Jarvis", f"Recordatorio: {label}"),
        )
        return _result("set_timer", f"Te aviso en {minutes:g} minutos: {label}.")


# ---------------------------------------------------------------------------
# Listas y notas
# ---------------------------------------------------------------------------

_DEFAULT_LIST = "compras"
# Gemini puede pedir varias altas a la vez (hilos en paralelo): leer, cambiar y
# guardar el archivo tiene que ser una sola operación o se pierden elementos.
_LISTS_LOCK = threading.Lock()


def _lists_path() -> Path:
    from openjarvis.core.config import get_config_dir

    return Path(get_config_dir()) / "jarvis_lists.json"


def _list_key(name: str) -> str:
    text = unicodedata.normalize("NFKD", name.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\b(la|el|mi|lista|de|del)\b", " ", text)
    return " ".join(text.split()) or _DEFAULT_LIST


def _load_lists() -> Dict[str, List[str]]:
    path = _lists_path()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _save_lists(lists: Dict[str, List[str]]) -> None:
    path = _lists_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(lists, ensure_ascii=False, indent=2), encoding="utf-8")


@ToolRegistry.register("manage_list")
class ManageListTool(BaseTool):
    """Listas y notas del usuario (compras, tareas, notas), guardadas en su PC."""

    tool_id = "manage_list"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="manage_list",
            description=(
                "Keep the user's lists and notes on their PC: add, remove or show "
                "items, or clear a list. Lists by name: 'compras' (default), "
                "'tareas', 'notas', or any other. Use 'notas' for 'anota que...'."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["add", "remove", "show", "clear"],
                    },
                    "list": {"type": "string", "description": "List name"},
                    "item": {"type": "string", "description": "Item for add/remove"},
                },
                "required": ["action"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        with _LISTS_LOCK:
            return self._apply(params)

    def _apply(self, params: Dict[str, Any]) -> ToolResult:
        action = str(params.get("action", "show"))
        key = _list_key(str(params.get("list") or _DEFAULT_LIST))
        item = str(params.get("item") or "").strip()
        lists = _load_lists()
        items = lists.get(key, [])

        if action in ("add", "remove") and not item:
            return _result("manage_list", "Falta el elemento.", False)
        if action == "add":
            items.append(item)
            lists[key] = items
            _save_lists(lists)
            return _result("manage_list", f"Agregué '{item}' a la lista {key}.")
        if action == "remove":
            remaining = [i for i in items if i.lower() != item.lower()]
            if len(remaining) == len(items):
                return _result(
                    "manage_list", f"'{item}' no está en la lista {key}.", False
                )
            lists[key] = remaining
            _save_lists(lists)
            return _result("manage_list", f"Quité '{item}' de la lista {key}.")
        if action == "clear":
            lists[key] = []
            _save_lists(lists)
            return _result("manage_list", f"Vacié la lista {key}.")
        if not items:
            return _result("manage_list", f"La lista {key} está vacía.")
        return _result("manage_list", f"Lista {key}: " + "; ".join(items))


# ---------------------------------------------------------------------------
# Alarmas a una hora
# ---------------------------------------------------------------------------


def _now() -> dt.datetime:
    return dt.datetime.now()


@ToolRegistry.register("set_alarm")
class SetAlarmTool(BaseTool):
    """Alarma a una hora del día (hoy o, si ya pasó, mañana)."""

    tool_id = "set_alarm"

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="set_alarm",
            description=(
                "Set an alarm for a clock time in 24-hour HH:MM format (e.g. "
                "'despiértame a las 6' -> '06:00', 'a las 3 de la tarde' -> '15:00'). "
                "Rings today, or tomorrow if that time already passed."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "time": {"type": "string", "description": "HH:MM, 24-hour"},
                    "label": {"type": "string", "description": "What it is for"},
                },
                "required": ["time"],
            },
            category="assistant",
        )

    def execute(self, **params: Any) -> ToolResult:
        if (blocked := _windows_only("set_alarm")) is not None:
            return blocked
        match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(params.get("time", "")))
        if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
            return _result(
                "set_alarm", "La hora debe tener formato HH:MM (24 horas).", False
            )
        now = _now()
        target = now.replace(
            hour=int(match.group(1)),
            minute=int(match.group(2)),
            second=0,
            microsecond=0,
        )
        if target <= now:
            target += dt.timedelta(days=1)
        hour = target.strftime("%H:%M")
        label = str(params.get("label") or "").strip()
        text = f"Alarma de las {hour}" + (f": {label}" if label else "")
        _schedule(
            (target - now).total_seconds(), lambda: _desktop.show_alert("Jarvis", text)
        )
        day = "hoy" if target.date() == now.date() else "mañana"
        return _result("set_alarm", f"Alarma puesta para {day} a las {hour}.")


__all__ = [
    "CopyToClipboardTool",
    "ManageListTool",
    "SetAlarmTool",
    "LookAtScreenTool",
    "ReadClipboardTool",
    "SetTimerTool",
    "WeatherTool",
    "describe_weather_code",
]
