"""CampusEye AI 2.0 桌面程式

點兩下就直接開啟軟體視窗（不會出現啟動器，也不會打開瀏覽器）。
後端只在本機的隨機埠號運作，並且需要每次啟動時產生的存取權杖。
"""
from __future__ import annotations

import socket
import sys
import threading


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def show_error(title: str, message: str) -> None:
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:
        print(f"{title}: {message}", file=sys.stderr)


def main() -> None:
    try:
        import webview
    except ImportError:
        show_error("CampusEye AI", "缺少 pywebview 套件，請先執行：py -m pip install -r requirements.txt")
        return

    from werkzeug.serving import make_server

    import app as backend
    import security

    port = free_port()
    backend.app.config["CE_PORT"] = port
    server = make_server("127.0.0.1", port, backend.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    window = webview.create_window(
        "CampusEye AI 2.0",
        f"http://127.0.0.1:{port}/?t={security.SESSION_TOKEN}",
        width=1440, height=920, min_size=(1100, 700),
        background_color="#0A0F1E", text_select=True,
    )

    def on_closed():
        backend.monitor.stop()
        backend.audit("系統關閉", "使用者關閉程式")
        server.shutdown()

    window.events.closed += on_closed
    # private_mode=True：不保留瀏覽紀錄與快取，權杖不會留在電腦上
    webview.start(private_mode=True)


if __name__ == "__main__":
    main()
