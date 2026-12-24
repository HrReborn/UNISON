from __future__ import annotations

import base64
import io
import os
import socket
import sys
import threading
import time
from typing import Any, Dict, Optional

# Guard stdout/stderr when frozen with PyInstaller --noconsole
if sys.stdout is None:
    sys.stdout = io.StringIO()
if sys.stderr is None:
    sys.stderr = io.StringIO()

import uvicorn
import webview

from app import app


def _find_free_port(preferred: int = 8766) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("127.0.0.1", preferred))
            return preferred
        except OSError:
            s.bind(("127.0.0.1", 0))
            return int(s.getsockname()[1])


def _wait_for_port(host: str, port: int, timeout: float = 12.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.25)
            if s.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.08)
    return False


class DesktopBridge:
    """Native Windows OS integration exposed to frontend JS via window.pywebview.api."""

    def __init__(self) -> None:
        self._window: Optional[webview.Window] = None

    def attach_window(self, win: webview.Window) -> None:
        self._window = win

    def save_text_file(
        self,
        default_filename: str,
        content: str,
        file_type_desc: str = "所有文件 (*.*)",
    ) -> Dict[str, Any]:
        if not self._window:
            return {"saved": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=default_filename,
            file_types=(file_type_desc, "所有文件 (*.*)"),
        )
        if not result:
            return {"saved": False}
        target_path = result[0] if isinstance(result, (list, tuple)) else str(result)
        if not target_path:
            return {"saved": False}
        with open(target_path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
        return {"saved": True, "path": target_path}

    def save_binary_file(
        self,
        default_filename: str,
        b64_content: str,
        file_type_desc: str = "Excel 工作簿 (*.xlsx)",
    ) -> Dict[str, Any]:
        if not self._window:
            return {"saved": False}
        result = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            save_filename=default_filename,
            file_types=(file_type_desc, "所有文件 (*.*)"),
        )
        if not result:
            return {"saved": False}
        target_path = result[0] if isinstance(result, (list, tuple)) else str(result)
        if not target_path:
            return {"saved": False}
        raw = base64.b64decode(b64_content)
        with open(target_path, "wb") as f:
            f.write(raw)
        return {"saved": True, "path": target_path}

    def print_window(self) -> bool:
        if self._window:
            self._window.evaluate_js("window.print();")
            return True
        return False


def main() -> None:
    # Enable High-DPI crisp rendering on Windows 10/11
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass

    port = _find_free_port(8766)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
    )
    server = uvicorn.Server(config)

    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()
    _wait_for_port("127.0.0.1", port, timeout=12.0)

    bridge = DesktopBridge()
    win = webview.create_window(
        title="CAD 智能识图 · 零件确认 · 自动套料工作台",
        url=f"http://127.0.0.1:{port}",
        js_api=bridge,
        width=1440,
        height=900,
        min_size=(1100, 700),
        background_color="#f3f5f8",
        text_select=False,
    )
    bridge.attach_window(win)

    def _on_closed() -> None:
        server.should_exit = True

    win.events.closed += _on_closed

    # Launch native Windows Edge WebView2 desktop window
    webview.start(gui="edgechromium", debug=False)
    server.should_exit = True


if __name__ == "__main__":
    main()
