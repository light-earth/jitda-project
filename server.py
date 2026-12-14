import json
import os
import secrets
import threading
import uuid
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "classroom-data.json"
TEACHER_PASSWORD = os.environ.get("TEACHER_PASSWORD", "1234")
TEACHER_TOKEN = secrets.token_urlsafe(32)
DATA_LOCK = threading.Lock()


def now():
    return datetime.now(timezone.utc).isoformat()


def load_groups():
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_groups(groups):
    temporary = DATA_FILE.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(groups, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary.replace(DATA_FILE)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, format, *args):
        pass

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return None

    def teacher_authorized(self):
        return secrets.compare_digest(
            self.headers.get("Authorization", ""), f"Bearer {TEACHER_TOKEN}"
        )

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/teacher/groups":
            if not self.teacher_authorized():
                return self.send_json(
                    401, {"error": "교사용 화면에 다시 로그인해 주세요."}
                )
            with DATA_LOCK:
                groups = sorted(
                    load_groups(),
                    key=lambda group: group.get("updatedAt", ""),
                    reverse=True,
                )
            return self.send_json(200, {"groups": groups})
        if path.startswith("/api/teacher/groups/"):
            if not self.teacher_authorized():
                return self.send_json(
                    401, {"error": "교사용 화면에 다시 로그인해 주세요."}
                )
            group_id = unquote(path.rsplit("/", 1)[-1])
            with DATA_LOCK:
                group = next(
                    (item for item in load_groups() if item.get("id") == group_id), None
                )
            return (
                self.send_json(200, {"group": group})
                if group
                else self.send_json(404, {"error": "모둠 기록을 찾을 수 없어요."})
            )
        return super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        data = self.read_json()
        if data is None:
            return self.send_json(400, {"error": "입력 내용을 확인해 주세요."})
        if path == "/api/teacher/login":
            password = str(data.get("password", ""))
            if not secrets.compare_digest(password, TEACHER_PASSWORD):
                return self.send_json(
                    403, {"error": "비밀번호가 맞지 않아요. 다시 확인해 주세요."}
                )
            return self.send_json(200, {"token": TEACHER_TOKEN})
        if path == "/api/groups":
            name = str(data.get("name", "")).strip()[:32]
            experiment = str(data.get("experiment", ""))
            if not name or experiment not in {"combustion", "temperature", "light"}:
                return self.send_json(
                    400, {"error": "모둠 이름과 실험 주제를 확인해 주세요."}
                )
            with DATA_LOCK:
                groups = load_groups()
                existing = next(
                    (
                        g
                        for g in reversed(groups)
                        if g.get("name", "").casefold() == name.casefold()
                    ),
                    None,
                )
                if existing and not data.get("forceNew"):
                    return self.send_json(200, {"existing": True, "group": existing})
                group = {
                    "id": str(uuid.uuid4()),
                    "name": name,
                    "experiment": experiment,
                    "createdAt": now(),
                    "updatedAt": now(),
                    "status": "첫 결론 작성",
                    "coachStep": 0,
                    "hintCount": 0,
                    "messages": [],
                    "firstConclusion": "",
                    "finalConclusion": "",
                }
                groups.append(group)
                save_groups(groups)
            return self.send_json(201, {"existing": False, "group": group})
        return self.send_json(404, {"error": "요청한 주소를 찾을 수 없어요."})

    def do_PUT(self):
        path = urlparse(self.path).path
        if not path.startswith("/api/groups/"):
            return self.send_json(404, {"error": "요청한 주소를 찾을 수 없어요."})
        data = self.read_json()
        if data is None:
            return self.send_json(400, {"error": "입력 내용을 확인해 주세요."})
        group_id = unquote(path.rsplit("/", 1)[-1])
        with DATA_LOCK:
            groups = load_groups()
            index = next(
                (i for i, group in enumerate(groups) if group.get("id") == group_id),
                None,
            )
            if index is None:
                return self.send_json(404, {"error": "모둠 기록을 찾을 수 없어요."})
            original = groups[index]
            for key in (
                "firstConclusion",
                "finalConclusion",
                "sensorData",
                "graphData",
                "graphObservation",
                "changeDirection",
                "messages",
                "coachStep",
                "hintCount",
                "status",
                "completedAt",
            ):
                if key in data:
                    original[key] = data[key]
            original["updatedAt"] = now()
            save_groups(groups)
        return self.send_json(200, {"group": original})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "3000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"탐구 한 걸음 서버 실행 중: 0.0.0.0:{port}")
    server.serve_forever()
