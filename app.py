"""Web application entry point for Spatial Noise Mapper & Intervention Studio.

Run with:
    python app.py
or:
    uvicorn app:app --host 127.0.0.1 --port 8000 --reload
"""

from __future__ import annotations

import argparse
import threading
import webbrowser

import uvicorn

from src.web_api import create_app

app = create_app()


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch the Spatial Noise Mapper Web Application.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (default: 8000).")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser.")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    print(f"Starting Spatial Noise Mapper Web Studio at {url}")

    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
