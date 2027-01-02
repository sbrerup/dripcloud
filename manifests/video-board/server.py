"""The video board: one page and a small JSON store. Standard library only.

GET    /api/board[?rev=N]    all videos, research and posts; 204 if nothing changed since revision N
GET    /api/discarded        the videos and research that were discarded, with their posts
GET    /api/<kind>/<id>      one document (kind: videos, research, scripts, posts)
PUT    /api/<kind>/<id>      write the whole document
PATCH  /api/<kind>/<id>      write some fields; null removes a field
DELETE /api/<kind>/<id>      delete it for good; on a video or research, also its script, picture and posts
GET    /pictures/<id>        the picture of the video or research with that id, as an image

A picture is written like a document, PUT /api/pictures/<id>, with the fields `type` (such as
image/jpeg) and `data` (the file in base64). The page shows it once the card has `picture: true`.

Discarding is a write like any other: a video or research with the field `discarded` leaves the
board and moves to /api/discarded, with its script and thread, until the field is removed again.

Writes need the header X-Board: 1, which another website cannot make a browser send.
"""
import base64
import json
import os
import re
import signal
import sqlite3
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 256 * 1024
DOC = re.compile(r"/api/(videos|research|scripts|pictures|posts)/([A-Za-z0-9][A-Za-z0-9_-]{0,79})")
PICTURE = re.compile(r"/pictures/([A-Za-z0-9][A-Za-z0-9_-]{0,79})")
# Only what a browser shows as a picture and never runs, so no SVG.
PICTURE_TYPES = ("image/jpeg", "image/png", "image/webp", "image/gif")


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS docs (kind TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY (kind, id))")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (rev INTEGER NOT NULL)")
            self.db.execute("INSERT INTO meta SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM meta)")

    def _get(self, kind, id):
        row = self.db.execute("SELECT body FROM docs WHERE kind = ? AND id = ?", (kind, id)).fetchone()
        return json.loads(row[0]) if row else None

    def _put(self, kind, id, doc):
        self.db.execute("INSERT OR REPLACE INTO docs VALUES (?, ?, ?)", (kind, id, json.dumps(doc, ensure_ascii=False)))
        self.db.execute("UPDATE meta SET rev = rev + 1")

    def get(self, kind, id):
        with self.lock:
            return self._get(kind, id)

    def put(self, kind, id, doc):
        with self.lock, self.db:
            self._put(kind, id, doc)
        return doc

    def patch(self, kind, id, fields):
        with self.lock, self.db:
            doc = self._get(kind, id)
            if doc is None:
                return None
            doc = {k: v for k, v in {**doc, **fields}.items() if v is not None}
            self._put(kind, id, doc)
            return doc

    def delete(self, kind, id):
        with self.lock, self.db:
            self.db.execute("DELETE FROM docs WHERE kind = ? AND id = ?", (kind, id))
            if kind in ("videos", "research"):
                self.db.execute("DELETE FROM docs WHERE kind IN ('scripts', 'pictures') AND id = ?", (id,))
                self.db.execute("DELETE FROM docs WHERE kind = 'posts' AND json_extract(body, '$.video') = ?", (id,))
            self.db.execute("UPDATE meta SET rev = rev + 1")

    def board(self, known=None, discarded=False):
        """What is on the board, or what was discarded from it. A post follows its video or research."""
        with self.lock:
            rev = self.db.execute("SELECT rev FROM meta").fetchone()[0]
            if str(rev) == known:
                return None
            result, away = {"rev": rev, "videos": [], "research": [], "posts": []}, set()
            for kind, id, body in self.db.execute("SELECT kind, id, body FROM docs WHERE kind NOT IN ('scripts', 'pictures') ORDER BY id"):
                doc = {**json.loads(body), "id": id}
                # taste -1 is how the first version of the page stored "Not for me".
                if kind != "posts" and (doc.get("discarded") or doc.get("taste") == -1):
                    away.add(id)
                result[kind].append(doc)
            for kind, key in (("videos", "id"), ("research", "id"), ("posts", "video")):
                result[kind] = [doc for doc in result[kind] if (doc.get(key) in away) == discarded]
            return result


def is_picture(doc):
    try:
        return doc.get("type") in PICTURE_TYPES and bool(base64.b64decode(doc["data"], validate=True))
    except (KeyError, TypeError, ValueError):
        return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 30
    store = None
    page = b""

    def reply(self, status, body=None, kind="application/json"):
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if body is not None:
            self.send_header("Content-Type", kind)
        if status != 204:
            self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def fail(self, status, message):
        self.close_connection = True
        self.reply(status, {"error": message})

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            return self.reply(200, self.page, "text/html; charset=utf-8")
        if url.path == "/healthz":
            self.store.get("videos", "health")
            return self.reply(200, {"ok": True})
        if url.path == "/api/board":
            board = self.store.board(parse_qs(url.query).get("rev", [None])[0])
            return self.reply(200, board) if board else self.reply(204)
        if url.path == "/api/discarded":
            return self.reply(200, self.store.board(discarded=True))
        if match := PICTURE.fullmatch(url.path):
            doc = self.store.get("pictures", match[1])
            return self.reply(200, base64.b64decode(doc["data"]), doc["type"]) if doc else self.fail(404, "not found")
        match = DOC.fullmatch(url.path)
        doc = match and self.store.get(*match.groups())
        return self.reply(200, doc) if doc is not None else self.fail(404, "not found")

    do_HEAD = do_GET

    def write(self):
        match = DOC.fullmatch(urlsplit(self.path).path)
        if not match:
            return self.fail(404, "not found")
        if self.headers.get("X-Board") != "1":
            return self.fail(403, "the header X-Board: 1 is missing")
        if self.command == "DELETE":
            self.store.delete(*match.groups())
            return self.reply(204)
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal():
            return self.fail(411, "Content-Length is missing")
        if int(length) > MAX_BODY:
            return self.fail(413, "the document is too large")
        try:
            doc = json.loads(self.rfile.read(int(length)))
        except ValueError:
            return self.fail(400, "the body is not JSON")
        if not isinstance(doc, dict):
            return self.fail(400, "the body is not a JSON object")
        doc.pop("id", None)
        if match[1] == "pictures" and not (self.command == "PUT" and is_picture(doc)):
            return self.fail(400, "a picture is written whole, with an image type and its data in base64")
        doc = (self.store.put if self.command == "PUT" else self.store.patch)(*match.groups(), doc)
        return self.reply(200, doc) if doc is not None else self.fail(404, "not found")

    do_PUT = do_PATCH = do_DELETE = write

    def log_message(self, format, *args):
        if self.path != "/healthz" and not self.path.startswith("/api/board"):
            super().log_message(format, *args)


def serve(database, page, port):
    Handler.store = Store(database)
    Handler.page = Path(page).read_bytes()
    return ThreadingHTTPServer(("", port), Handler)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    server = serve(os.environ.get("BOARD_DB", "/data/board.db"), Path(__file__).with_name("index.html"), 8080)
    print("listening on 8080", flush=True)
    server.serve_forever()
