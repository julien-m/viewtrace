"""Local fixture serving the application and its independently queried test store."""

import argparse
import hashlib
import json
import threading
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).parent
FILES = {
    "/": ("index.html", "text/html"),
    "/product.css": ("product.css", "text/css"),
    "/product.js": ("product.js", "text/javascript"),
}
CASES = {
    "empty",
    "ready",
    "submitting",
    "error",
    "confirmation",
    "guard",
    "double-click",
    "details",
}


def build_id(defect: str, assets: dict[str, bytes]) -> str:
    digest = hashlib.sha256(defect.encode())
    digest.update(Path(__file__).read_bytes())
    for path in sorted(assets):
        digest.update(assets[path])
    return digest.hexdigest()


class App(BaseHTTPRequestHandler):
    defect: ClassVar[str] = "none"
    assets: ClassVar[dict[str, bytes]]
    build: ClassVar[str]
    rows: ClassVar[dict[str, list[str]]] = {}
    lock = threading.Lock()
    pending = threading.Event()

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_bytes(
        self, code: HTTPStatus, body: bytes, content_type: str, *, case: str | None = None
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        if case is not None:
            self.send_header("X-ViewTrace-Build", self.build)
            self.send_header(
                "Set-Cookie", f"fixture_case={case}; Path=/; HttpOnly; SameSite=Strict"
            )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            return

    def send_json(self, code: HTTPStatus, payload: dict[str, object]) -> None:
        self.send_bytes(code, json.dumps(payload).encode(), "application/json")

    def get_case(self) -> str:
        cookies: SimpleCookie = SimpleCookie(self.headers.get("Cookie", ""))
        case = cookies.get("fixture_case")
        return case.value if case and case.value in CASES else ""

    def do_GET(self) -> None:
        target = urlsplit(self.path)
        if target.path == "/api/observations":
            with self.lock:
                rows = list(self.rows.get(self.get_case(), []))
            self.send_json(HTTPStatus.OK, {"count": len(rows), "folders": rows})
            return
        if target.path not in FILES:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        _, content_type = FILES[target.path]
        body = self.assets[target.path]
        case = None
        if target.path == "/":
            requested = parse_qs(target.query).get("case", ["empty"])[0]
            if requested not in CASES:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            case = requested
            with self.lock:
                self.rows[case] = []
        self.send_bytes(HTTPStatus.OK, body, content_type, case=case)

    def do_POST(self) -> None:
        case = self.get_case()
        if self.path != "/api/folders" or not case:
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if case == "submitting":
            self.pending.wait(10)
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"effect": "none"})
            return
        if case == "error":
            self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"effect": "none"})
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        folder = request.get("folder")
        if not isinstance(folder, str) or not folder.strip():
            self.send_json(HTTPStatus.BAD_REQUEST, {"effect": "none"})
            return
        if self.defect != "effect":
            with self.lock:
                self.rows[case].append(folder)
        self.send_json(HTTPStatus.CREATED, {"effect": "accepted"})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--defect", choices=("none", "effect", "spacing"), default="none")
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    App.defect = args.defect
    assets = {path: (ROOT / name).read_bytes() for path, (name, _) in FILES.items()}
    if args.defect == "spacing":
        assets["/product.css"] += b"\nmain { gap: 32px; }\n"
    App.assets = assets
    App.build = build_id(args.defect, assets)
    with ThreadingHTTPServer(("127.0.0.1", args.port), App) as server:
        print(
            json.dumps({"url": f"http://127.0.0.1:{server.server_port}", "build": App.build}),
            flush=True,
        )
        server.serve_forever()


if __name__ == "__main__":
    main()
