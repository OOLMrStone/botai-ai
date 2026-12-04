"""Review OCR references and model readings on loopback."""

import argparse
from datetime import datetime, timezone
from fcntl import LOCK_EX, flock
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import re
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DEFAULT_DATA = HERE.parent / ".testing-local/ocr14/review"
DEFAULT_SNAPSHOT = DEFAULT_DATA.parent / "provider-default/ocr-snapshot.json"
KATEX = HERE / "node_modules/katex/dist"
CASE = re.compile(r"13\.[1-6]\.[1-4]")
PHOTO = re.compile(r"solution(?:-0[12])?\.png")
FONT = re.compile(r"KaTeX_[A-Za-z-]+\.(?:woff2?|ttf)")
DELIMITER = re.compile(r"\\\\|\\\$|\\[()[\]]|\$\$|\$")
CLOSING = {"$": "$", "$$": "$$", r"\(": r"\)", r"\[": r"\]"}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def unbalanced_math(line):
    closing = None
    for match in DELIMITER.finditer(line):
        token = match.group()
        if token in {r"\\", r"\$"}:
            continue
        if closing is None:
            closing = CLOSING.get(token)
            if closing is None:
                return True
        elif token == closing:
            closing = None
        else:
            return True
    return closing is not None


class CaseReview:
    def __init__(self, path):
        self.path = path
        self.lock_path = path.with_suffix(".lock")

    def state(self):
        return read_json(self.path) if self.path.exists() else {}

    def update(self, case, revision, fields):
        with self.lock_path.open("a") as lock:
            flock(lock, LOCK_EX)
            state = self.state()
            current = self.case(case, state)
            if current["revision"] != revision:
                return None
            state[case] = {
                **fields, "revision": revision + 1,
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            pending = self.path.with_suffix(".tmp")
            pending.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            pending.replace(self.path)
            return self.case(case, state)


class Drafts(CaseReview):
    def __init__(self, root):
        self.root = root.resolve()
        super().__init__(self.root / ".review-state.json")
        self.references = {
            path.name: read_json(path / "ocr-reference.json")
            for path in sorted(self.root.iterdir())
            if CASE.fullmatch(path.name) and (path / "ocr-reference.json").is_file()
        }
        if not self.references:
            raise ValueError("No OCR reference drafts found")
        self.case_ids = tuple(self.references)

    def case(self, case, current):
        reference = self.references[case]
        saved = current.get(case, {})
        return {
            "id": case, "lines": saved.get("lines", reference["lines"]),
            "photos": [photo["file"] for photo in reference["photos"]],
            "notes": reference.get("review_notes", []),
            "status": saved.get("status", "new"), "revision": saved.get("revision", 0),
        }

    def save(self, case, payload):
        if not isinstance(payload, dict) or set(payload) != {"lines", "approve", "revision"}:
            raise ValueError("Invalid change")
        lines = payload["lines"]
        if (not isinstance(lines, list) or not 1 <= len(lines) <= 400
                or not all(isinstance(line, str) and line.strip() and len(line) <= 8000
                           and "\n" not in line and "\r" not in line for line in lines)
                or type(payload["approve"]) is not bool or type(payload["revision"]) is not int):
            raise ValueError("Invalid OCR lines or revision")
        if payload["approve"] and any(map(unbalanced_math, lines)):
            raise ValueError("Unbalanced math delimiters")
        return self.update(case, payload["revision"], {
            "lines": lines, "status": "approved" if payload["approve"] else "edited",
        })


class DeepSeekReview(CaseReview):
    def __init__(self, drafts, snapshot):
        data = snapshot.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        super().__init__(snapshot.with_name(f"human-review-{digest[:12]}.json"))
        self.cases = json.loads(data)["cases"]
        self.case_ids = tuple(sorted(self.cases))
        report_path = snapshot.with_name("accuracy-baseline.json")
        report = read_json(report_path) if report_path.is_file() else {}
        self.judgments = (report.get("cases", {})
                          if report.get("sha256", {}).get("frozen_ocr_outputs") == digest else {})
        calibrated_path = snapshot.with_name("accuracy-calibrated.json")
        calibrated = read_json(calibrated_path) if calibrated_path.is_file() else {}
        if calibrated.get("sha256", {}).get("frozen_ocr_outputs") == digest:
            self.judgments.update({case: {**verdict, "calibrated": True}
                                   for case, verdict in calibrated.get("cases", {}).items()})
        self.images = {}
        for case in self.case_ids:
            photos = {name: (drafts.root / case / name).read_bytes()
                      for name in drafts.case(case, {})["photos"]}
            actual = [hashlib.sha256(content).hexdigest() for content in photos.values()]
            if actual != self.cases[case]["image_sha256"]:
                raise ValueError(f"Photo does not match the saved DeepSeek run: {case}")
            self.images[case] = photos

    def case(self, case, current):
        saved = current.get(case, {})
        return {
            "id": case, "photos": list(self.images[case]),
            "lines": [row["text"] for row in self.cases[case].get("lines", [])],
            "status": saved.get("verdict") or "new", "verdict": saved.get("verdict"),
            "comment": saved.get("comment", ""), "revision": saved.get("revision", 0),
            "astra": self.judgments.get(case),
        }

    def save(self, case, payload):
        if (not isinstance(payload, dict) or set(payload) != {"verdict", "comment", "revision"}
                or payload["verdict"] not in ("yes", "almost", "no") or not isinstance(payload["comment"], str)
                or len(payload["comment"]) > 6000 or type(payload["revision"]) is not int):
            raise ValueError("Invalid verdict")
        return self.update(case, payload["revision"], {
            "verdict": payload["verdict"], "comment": payload["comment"].strip(),
        })


def handler(drafts, deepseek=None):
    reviews = {"cases": drafts}
    if deepseek is not None:
        reviews["deepseek"] = deepseek

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, kind):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json(self, status, value):
            self.send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def file(self, path):
            if path.is_file():
                self.send(200, path.read_bytes(), mimetypes.guess_type(path)[0] or "application/octet-stream")
            else:
                self.json(404, {"error": "Файл не найден"})

        def do_GET(self):
            if not self.allowed_host():
                self.json(403, {"error": "Разрешён только локальный адрес"})
                return
            path = urlsplit(self.path).path
            if path == "/":
                self.file(HERE / "index.html")
            elif path == "/app.js":
                self.file(HERE / "app.js")
            elif path in {"/katex/katex.min.css", "/katex/katex.min.js", "/katex/auto-render.min.js"}:
                name = path.rsplit("/", 1)[-1]
                self.file(KATEX / ("contrib/" + name if name.startswith("auto-") else name))
            elif path.startswith("/katex/fonts/") and FONT.fullmatch(path.removeprefix("/katex/fonts/")):
                self.file(KATEX / path.removeprefix("/katex/"))
            else:
                parts = path.strip("/").split("/")
                review = reviews.get(parts[1]) if len(parts) >= 2 and parts[0] == "api" else None
                if review is not None and len(parts) == 2:
                    state = review.state()
                    self.json(200, [{"id": key, "status": review.case(key, state)["status"]}
                                    for key in review.case_ids])
                elif review is not None and len(parts) == 3 and parts[2] in review.case_ids:
                    self.json(200, review.case(parts[2], review.state()))
                elif (len(parts) == 3 and parts[0] == "deepseek-photo" and deepseek is not None
                      and parts[2] in deepseek.images.get(parts[1], {})):
                    self.send(200, deepseek.images[parts[1]][parts[2]], "image/png")
                elif (len(parts) == 3 and parts[0] == "photo" and parts[1] in drafts.references
                      and PHOTO.fullmatch(parts[2])
                      and parts[2] in drafts.case(parts[1], {})["photos"]):
                    self.file(drafts.root / parts[1] / parts[2])
                else:
                    self.json(404, {"error": "Страница не найдена"})

        def allowed_host(self):
            return self.headers.get("Host") in {
                f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}",
            }

        def do_PUT(self):
            host = self.headers.get("Host")
            if (not self.allowed_host() or self.headers.get("Origin") != f"http://{host}"
                    or self.headers.get_content_type() != "application/json"):
                self.json(403, {"error": "Запись доступна со страницы сверки"})
                return
            parts = urlsplit(self.path).path.strip("/").split("/")
            review = reviews.get(parts[1]) if len(parts) == 3 and parts[0] == "api" else None
            if review is None or parts[2] not in review.case_ids:
                self.json(404, {"error": "Работа не найдена"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 1_000_000:
                    raise ValueError("Invalid size")
                result = review.save(parts[2], json.loads(self.rfile.read(length)))
            except ValueError:
                message = "Проверьте вердикт и комментарий" if review is deepseek else "Проверьте строки эталона"
                self.json(400, {"error": message})
                return
            except OSError:
                self.json(500, {"error": "Не удалось записать изменения на диск"})
                return
            if result is None:
                self.json(409, {"error": "Работа изменилась в другом окне. Скопируйте правки и обновите страницу."})
            else:
                self.json(200, result)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drafts", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--port", type=int, default=13114)
    args = parser.parse_args()
    if not (KATEX / "katex.min.js").is_file():
        parser.error("Run npm --prefix research/review ci from the repository root")
    drafts = Drafts(args.drafts)
    snapshot = args.snapshot or (DEFAULT_SNAPSHOT if args.drafts == DEFAULT_DATA else None)
    deepseek = DeepSeekReview(drafts, snapshot) if snapshot and snapshot.is_file() else None
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler(drafts, deepseek))
    print(f"OCR review: http://127.0.0.1:{server.server_port}", flush=True)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    main()
