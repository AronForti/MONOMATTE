"""Finto server dell'API release di GitHub, in locale, per collaudare gli aggiornamenti senza pubblicare nulla.

Uso nei test:
    srv = MockGitHub(asset_dir)               # cartella con gli zip e i .sha256 da servire
    srv.add_release("0.2.0", notes="### Novità\n- …", zip_name="MONOMATTE-v0.2.0.zip")
    srv.start()                               # porta libera su 127.0.0.1
    os.environ["MONOMATTE_UPDATE_API"] = srv.base_url
    ...
    srv.stop()

Da riga di comando (per provare la finestra di aggiornamento a mano o fare gli screenshot):
    python tests/mock_github.py --port 8765 --dir <cartella zip> --release 0.2.0:"note"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = "AronForti/MONOMATTE"


class MockGitHub:
    def __init__(self, asset_dir: Path, port: int = 0, digest_in_api: bool = True):
        self.asset_dir = Path(asset_dir)
        self.releases: list = []
        self.status_override: int | None = None     # es. 403 per simulare il limite di richieste
        self.requests: list = []
        self.digest_in_api = digest_in_api
        self._port = port
        self._srv: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._srv is not None
        return f"http://127.0.0.1:{self._srv.server_address[1]}"

    def add_release(self, version: str, notes: str = "", zip_name: str | None = None, draft: bool = False,
                    prerelease: bool = False, published_at: str = "2026-12-21T10:00:00Z",
                    with_sha_file: bool = True) -> None:
        self.releases.append(dict(version=version, notes=notes, zip_name=zip_name, draft=draft,
                                  prerelease=prerelease, published_at=published_at, with_sha_file=with_sha_file))

    def _release_json(self, r: dict) -> dict:
        tag = f"v{r['version']}"
        assets = []
        if r["zip_name"]:
            zp = self.asset_dir / r["zip_name"]
            data = zp.read_bytes() if zp.is_file() else b""
            a = {"name": r["zip_name"], "size": len(data),
                 "browser_download_url": f"{self.base_url}/download/{tag}/{r['zip_name']}"}
            if self.digest_in_api and data:
                a["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
            assets.append(a)
            if r["with_sha_file"] and (self.asset_dir / (r["zip_name"] + ".sha256")).is_file():
                assets.append({"name": r["zip_name"] + ".sha256", "size": 80,
                               "browser_download_url": f"{self.base_url}/download/{tag}/{r['zip_name']}.sha256"})
        return {"tag_name": tag, "name": f"MONOMATTE {tag}", "body": r["notes"], "draft": r["draft"],
                "prerelease": r["prerelease"], "published_at": r["published_at"],
                "html_url": f"https://github.com/{REPO}/releases/tag/{tag}", "assets": assets}

    def start(self) -> "MockGitHub":
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):          # silenzioso
                pass

            def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                owner.requests.append(self.path)
                if owner.status_override:
                    self._send(owner.status_override, b'{"message":"rate limit"}')
                    return
                path = self.path.split("?", 1)[0]
                if path == f"/repos/{REPO}/releases":
                    rels = sorted(owner.releases, key=lambda r: r["published_at"], reverse=True)
                    self._send(200, json.dumps([owner._release_json(r) for r in rels]).encode("utf-8"))
                    return
                if path.startswith("/download/"):
                    name = path.rsplit("/", 1)[-1]
                    p = owner.asset_dir / name
                    if p.is_file():
                        self._send(200, p.read_bytes(), "application/octet-stream")
                        return
                self._send(404, b'{"message":"Not Found"}')

        self._srv = ThreadingHTTPServer(("127.0.0.1", self._port), Handler)
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None


def main() -> None:
    ap = argparse.ArgumentParser(description="Finto server release GitHub per MONOMATTE")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dir", default=".")
    ap.add_argument("--release", action="append", default=[], help="versione:note (ripetibile)")
    args = ap.parse_args()
    srv = MockGitHub(Path(args.dir), port=args.port)
    for spec in args.release:
        ver, _, notes = spec.partition(":")
        zip_name = f"MONOMATTE-v{ver}.zip"
        srv.add_release(ver, notes.replace("\\n", "\n"),
                        zip_name if (Path(args.dir) / zip_name).is_file() else None)
    srv.start()
    print(f"Mock GitHub su {srv.base_url} (CTRL+C per chiudere)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()
