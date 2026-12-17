"""Windows-native dynamic application & website launcher tools (ported from A.E.G.I.S.)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from typing import Any
import urllib.parse
import webbrowser

from openjarvis.core.registry import ToolRegistry
from openjarvis.core.types import ToolResult
from openjarvis.tools._stubs import BaseTool, ToolSpec

_APP_ALIASES = {
    "vscode": "code",
    "vs code": "code",
    "terminal": "wt",
    "command prompt": "cmd",
    "file explorer": "explorer",
    "chrome": "chrome",
    "notepad": "notepad",
    "calculator": "calc",
}

_SITE_ALIASES = {
    "youtube": "https://www.youtube.com",
    "github": "https://github.com/aryanrath51",
    "leetcode": "https://leetcode.com",
    "codeforces": "https://codeforces.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "chatgpt": "https://chatgpt.com",
}


def _find_start_menu_shortcut(app_name: str) -> str | None:
  """Searches Windows Start Menu folders for a matching .lnk shortcut."""
  target = app_name.lower().strip()
  search_dirs = [
      Path(os.environ.get("APPDATA", ""))
      / r"Microsoft\Windows\Start Menu\Programs",
      Path(os.environ.get("PROGRAMDATA", ""))
      / r"Microsoft\Windows\Start Menu\Programs",
  ]
  for base in search_dirs:
    if not base.exists():
      continue
    for shortcut in base.rglob("*.lnk"):
      if target in shortcut.stem.lower():
        return str(shortcut)
  return None


@ToolRegistry.register("open_application")
class OpenApplicationTool(BaseTool):
  """Dynamically opens any installed Windows desktop application."""

  tool_id = "open_application"

  @property
  def spec(self) -> ToolSpec:
    return ToolSpec(
        name="open_application",
        description=(
            "Launch any installed Windows desktop application by name "
            "(checks PATH, Start Menu .lnk shortcuts, and URI protocols)."
        ),
        parameters={
            "type": "object",
            "properties": {
                "app_name": {
                    "type": "string",
                    "description": (
                        "Name of the application to open (e.g. 'spotify',"
                        " 'vscode', 'discord')"
                    ),
                },
            },
            "required": ["app_name"],
        },
        category="system",
    )

  def execute(self, **params: Any) -> ToolResult:
    raw = str(params.get("app_name", "")).strip()
    if not raw:
      return ToolResult(
          tool_name=self.tool_id,
          content="No application name provided.",
          success=False,
      )

    key = raw.lower()
    cmd = _APP_ALIASES.get(key, raw)

    # 1. Check PATH
    exe_path = shutil.which(cmd)
    if exe_path:
      subprocess.Popen([exe_path], shell=False)
      return ToolResult(
          tool_name=self.tool_id,
          content=f"Launched {raw}.",
          success=True,
      )

    # 2. Check Windows Start Menu shortcuts (.lnk)
    shortcut = _find_start_menu_shortcut(raw)
    if shortcut:
      os.startfile(shortcut)
      return ToolResult(
          tool_name=self.tool_id,
          content=f"Launched {Path(shortcut).stem}.",
          success=True,
      )

    # 3. Fallback to registered URI protocol (e.g. spotify:, discord:)
    try:
      os.startfile(f"{key.replace(' ', '')}:")
      return ToolResult(
          tool_name=self.tool_id,
          content=f"Opened {raw}.",
          success=True,
      )
    except Exception as exc:
      return ToolResult(
          tool_name=self.tool_id,
          content=f"Could not find an installed app matching '{raw}': {exc}",
          success=False,
      )


@ToolRegistry.register("open_website")
class OpenWebsiteTool(BaseTool):
  """Opens any website, domain, or Google search in the default browser."""

  tool_id = "open_website"

  @property
  def spec(self) -> ToolSpec:
    return ToolSpec(
        name="open_website",
        description=(
            "Open any website URL, domain, known site name (e.g. 'youtube',"
            " 'github'), or fallback web search in the user's default browser."
        ),
        parameters={
            "type": "object",
            "properties": {
                "site": {
                    "type": "string",
                    "description": (
                        "Site name, domain, URL, or search query to open."
                    ),
                },
            },
            "required": ["site"],
        },
        category="system",
    )

  def execute(self, **params: Any) -> ToolResult:
    raw = str(params.get("site", "")).strip()
    if not raw:
      return ToolResult(
          tool_name=self.tool_id,
          content="No website or query provided.",
          success=False,
      )

    key = raw.lower().rstrip("/")
    if key in _SITE_ALIASES:
      url = _SITE_ALIASES[key]
    elif key.startswith(("http://", "https://")):
      url = raw
    elif "." in key and " " not in key:
      url = f"https://{raw}"
    elif " " not in key:
      url = f"https://www.{key}.com"
    else:
      url = f"https://www.google.com/search?q={urllib.parse.quote_plus(raw)}"

    webbrowser.open(url)
    return ToolResult(
        tool_name=self.tool_id,
        content=f"Opened {url} in your browser.",
        success=True,
    )


__all__ = ["OpenApplicationTool", "OpenWebsiteTool"]