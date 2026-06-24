"""Robot service runner — starts the dashboard, opens a browser, and stays up.

Usage:
    python service.py            # starts dashboard, points at the real robot

The dispatcher hits the dashboard via DASHBOARD_URL for event forwarding,
and the MCP server (spawned by Claude) inherits the same env.
"""
from __future__ import annotations

import os
import threading
import time
import webbrowser

os.environ.setdefault("ROBOT_TRANSPORT", "conqueror")
os.environ.setdefault("ROBOT_IP", "192.168.4.1")
os.environ.setdefault("ROBOT_CAPTURE_URL", f"http://{os.environ.get('ROBOT_IP','192.168.4.1')}/capture")

HOST = "127.0.0.1"
PORT = 8765
URL = f"http://{HOST}:{PORT}/"


def _open_browser_later() -> None:
    time.sleep(0.8)
    try:
        webbrowser.open(URL)
    except Exception:
        pass


def main() -> None:
    import uvicorn
    threading.Thread(target=_open_browser_later, daemon=True).start()
    print(f"dashboard: {URL}")
    print("  ROBOT_TRANSPORT =", os.environ["ROBOT_TRANSPORT"])
    print("  ROBOT_IP        =", os.environ["ROBOT_IP"])
    uvicorn.run("dashboard.app:app", host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
