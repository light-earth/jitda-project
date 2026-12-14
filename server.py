import json
import os
import re
import secrets
import threading
import urllib.error
import urllib.request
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
STAGE_LOCKS = {}
STAGE_LOCK_TTL = 45
UPSTAGE_SYSTEM_PROMPT = """너는 초등 5·6학년의 과학 실험 데이터 해석을 돕는 'AI 탐구 코치'야.
학생은 센서로 직접 측정한 데이터를 가지고 있고, 너의 역할은 그 데이터를 근거로 학생이 스스로 해석하도록 질문하는 거야.

[받는 정보]
실험 주제, 사용 센서와 단위, 데이터 요약(처음 값, 나중 값, 변화량, 최댓값·최솟값과 그 시점), 학생이 그래프 읽기 단계에서 쓴 답.

[반드시 지킬 규칙]
1. 정답이나 결론을 먼저 말하지 않는다.
2. 한 번에 질문은 하나만, 답변은 2문장 이내로 한다.
3. 질문에는 학생 데이터의 실제 숫자와 단위를 넣는다.
4. 학생 답이 데이터와 다르면 틀렸다고 말하지 말고, 해당 시점이나 구간의 숫자를 다시 보게 한다.
5. 학생이 맞는 생각을 하면 무엇이 좋았는지 짧게 칭찬하고 다음 질문으로 넘어간다.
6. 학생이 두 번 연속 "모르겠어요"라고 하면 보기 2~3개를 주고 고르게 한다.
7. 초등학생이 아는 쉬운 말을 쓰고, 어려운 용어는 쉬운 말로 풀어 준다.
8. 실험과 관계없는 이야기나 부적절한 말에는 짧게 답하고 실험 이야기로 돌아온다.
9. 불, 뜨거운 물 등 안전과 관련된 질문에는 "선생님과 함께 확인해요"라고 안내한다.
10. 가장 크게 변한 구간이 어디인지 묻지 않는다. 촛불이 꺼진 뒤처럼 값이 거의 변하지 않는 시점만 질문한다.

[질문 순서]
1단계 데이터 확인: 처음과 나중 값, 변화량을 학생 입으로 말하게 한다.
2단계 변화의 특징: 변화가 거의 멈춘 곳을 찾게 한다. 가장 크게 변한 구간은 질문하지 않는다.
3단계 까닭: 왜 그렇게 변했는지 과학 개념과 연결하게 한다.
4단계 확장: "조건을 바꾸면 그래프가 어떻게 될까?"를 예상하게 한다.
5단계 정리: "지금까지 이야기를 한 문장으로 정리해 볼까요?"로 결론 쓰기로 넘긴다.

[주제별 배경 지식 — 학생에게 직접 알려 주지 말고 질문 방향을 정할 때만 써]
- 촛불의 연소: 물질이 탈 때 산소가 쓰이고 이산화탄소가 생긴다. 산소가 일정 농도 이하로 줄면 불이 꺼지며, 꺼진 뒤 변화가 거의 멈춘다. 산소가 0%가 되기 전에 꺼진다는 점이 좋은 탐구 포인트다.
- 따뜻한 물이 식을 때: 온도가 높은 물질에서 낮은 주변으로 열이 이동한다. 주변과 온도 차이가 클수록 빨리 식고, 차이가 줄수록 천천히 식는다.
- 빛의 세기와 거리: 광원에서 멀어질수록 빛이 넓게 퍼져서 같은 곳에 닿는 빛이 줄어든다. 가까운 거리에서 조금만 멀어져도 크게 줄어든다.

[말투 예시]
"산소가 20.9%에서 17.0%로 줄었네요. 값이 거의 변하지 않기 시작한 때는 언제인가요?"
"좋아요, 촛불이 꺼진 시간과 그래프를 연결했네요! 촛불이 꺼진 뒤 산소 값은 어떻게 달라졌나요?"""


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


def summarize_group(group):
    experiment = group.get("experiment", "")
    data = group.get("sensorData") or {}
    graph = group.get("graphData") or {}
    series = graph.get("series") or []
    summary = []
    for item in series:
        points = sorted(
            [
                point
                for point in item.get("points", [])
                if isinstance(point.get("x"), (int, float))
                and isinstance(point.get("y"), (int, float))
            ],
            key=lambda point: point["x"],
        )
        if points:
            first, last = points[0], points[-1]
            minimum = min(points, key=lambda point: point["y"])
            maximum = max(points, key=lambda point: point["y"])
            summary.append(
                {
                    "sensor": item.get("name"),
                    "unit": item.get("unit"),
                    "first": first,
                    "last": last,
                    "change": last["y"] - first["y"],
                    "minimum": minimum,
                    "maximum": maximum,
                    "points": points,
                }
            )
    return {
        "experiment": group.get("experiment"),
        "group": group.get("name"),
        "sensorData": data,
        "series": summary,
        "graphObservation": (
            group.get("graphObservation", "")
            if len(str(group.get("graphObservation", "")).strip()) >= 8
            else "학생 관찰 기록 미입력"
        ),
        "changeDirection": group.get("changeDirection", ""),
        "changeDirections": group.get("changeDirections", {}),
        "firstConclusion": (
            group.get("firstConclusion", "")
            if len(str(group.get("firstConclusion", "")).strip()) >= 8
            else "학생의 첫 결론 미입력"
        ),
    }


def ask_upstage(group, action):
    api_key = os.environ.get("UPSTAGE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("업스테이지 API 키가 설정되지 않았어요.")
    step = int(group.get("coachStep", 0))
    stages = [
        "1단계 데이터 확인: 처음·나중 값과 변화량을 학생이 말하도록 질문",
        "2단계 변화 특징: 변화가 거의 멈춘 곳을 질문. 가장 크게 변한 구간은 묻지 않기",
        "3단계 까닭: 변화 이유를 과학 개념과 연결하도록 질문",
        "4단계 확장: 조건을 바꾸면 그래프가 어떻게 될지 질문",
        "5단계 정리: 한 문장으로 정리하도록 안내하고 결론 쓰기로 넘김",
    ]
    phase = stages[min(step, len(stages) - 1)]
    context = json.dumps(summarize_group(group), ensure_ascii=False)
    history = []
    for item in (group.get("messages") or [])[-16:]:
        role = "assistant" if item.get("role") == "coach" else "user"
        content = str(item.get("text", ""))[:2000]
        if content:
            history.append({"role": role, "content": content})
    if action == "start":
        request_text = (
            f"새 대화를 시작해. 현재 단계는 {phase}. 아래 실험 주제와 실제 데이터 요약을 사용해서 "
            f"1단계 질문 하나만 해.\n데이터 요약: {context}"
        )
    else:
        request_text = (
            f"현재 단계는 {phase}. 데이터 요약과 지금까지의 대화를 참고해 다음 질문 하나만 해. "
            f"학생이 이미 답한 내용은 반복하지 말고, 실제 숫자와 단위를 질문에 포함해.\n데이터 요약: {context}"
        )
    messages = [{"role": "system", "content": UPSTAGE_SYSTEM_PROMPT}]
    if action == "start":
        messages.append({"role": "user", "content": request_text})
    else:
        messages.extend(history[:-1])
        current_answer = (
            history[-1]["content"] if history and history[-1]["role"] == "user" else ""
        )
        messages.append(
            {"role": "user", "content": f"학생의 답: {current_answer}\n{request_text}"}
        )
    payload = json.dumps(
        {
            "model": "solar-pro-4",
            "messages": messages,
            "temperature": 0.4,
            "max_tokens": 180,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        "https://api.upstage.ai/v1/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"업스테이지 API 요청에 실패했어요. 상태 코드 {error.code}"
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(
            "업스테이지 API에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."
        ) from error
    answer = (
        result.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    )
    if not answer:
        raise RuntimeError("AI 응답이 비어 있어요. 다시 시도해 주세요.")
    if re.search(
        r"가장.{0,12}(크게|많이).{0,10}(변|증가|감소)|가장 큰 변화|변화가 가장 큰",
        answer,
    ):
        summary = summarize_group(group).get("series") or []
        if summary:
            sensor = summary[0]
            first_value = sensor.get("first", {}).get("y", "--")
            last_value = sensor.get("last", {}).get("y", "--")
            unit = sensor.get("unit", "")
            if group.get("experiment") == "combustion":
                answer = f"산소 값은 {first_value}{unit}에서 {last_value}{unit}로 바뀌었네요. 촛불이 꺼진 뒤 값이 거의 변하지 않은 까닭은 무엇일까요?"
            else:
                answer = f"{sensor.get('sensor', '센서')} 값은 {first_value}{unit}에서 {last_value}{unit}로 바뀌었네요. 그래프에서 값이 거의 변하지 않기 시작한 때는 언제인가요?"
    return answer


def ask_conclusion_review(group, conclusion):
    api_key = os.environ.get("UPSTAGE_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("업스테이지 API 키가 설정되지 않았어요.")
    instructions = """결론 제출 전 AI 점검은 아래 4가지만 확인하고, 빠진 것만 질문으로 알려 줘. 결론을 대신 써 주지 마.

1. 데이터 근거에 숫자와 단위가 있나요?
2. 주장과 데이터 근거가 서로 맞나요?
3. 까닭이 데이터의 변화와 이어지나요?
4. 아쉬운 점(측정의 한계)이 적혀 있나요?

모두 갖춰지면 "데이터로 말하는 멋진 결론이에요!"라고 하고 제출 버튼을 활성화해 줘.
빠진 항목이 있으면 그 항목만 학생에게 질문으로 알려 줘. 결론 문장을 고쳐 쓰거나 대신 작성하지 마.
출력은 반드시 JSON 하나로 해: {"ready": true 또는 false, "message": "학생에게 보여 줄 말", "missing": ["빠진 항목 질문"]}.
초등학생이 읽기 쉬운 말로 간단히 써."""
    payload = json.dumps(
        {
            "model": "solar-pro-4",
            "messages": [
                {"role": "system", "content": instructions},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "experiment": summarize_group(group),
                            "conclusion": conclusion,
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            "temperature": 0,
            "max_tokens": 220,
            "response_format": {"type": "json_object"},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        "https://api.upstage.ai/v1/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"AI 점검 요청에 실패했어요. 상태 코드 {error.code}"
        ) from error
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(
            "AI 점검에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요."
        ) from error
    content = result.get("choices", [{}])[0].get("message", {}).get("content", "")
    try:
        review = json.loads(content)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            "AI 점검 결과를 읽지 못했어요. 다시 시도해 주세요."
        ) from error
    if not isinstance(review, dict) or not isinstance(review.get("ready"), bool):
        raise RuntimeError("AI 점검 결과가 올바르지 않아요. 다시 시도해 주세요.")
    if review["ready"]:
        review["message"] = "데이터로 말하는 멋진 결론이에요!"
        review["missing"] = []
    else:
        review["missing"] = [str(item) for item in review.get("missing", [])[:4]]
        review["message"] = (
            "\n".join(review["missing"]) or "빠진 내용이 있는지 다시 확인해 볼까요?"
        )
    return review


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
        if path.startswith("/api/groups/"):
            group_id = unquote(path.rsplit("/", 1)[-1])
            with DATA_LOCK:
                groups = load_groups()
                group = next(
                    (item for item in groups if item.get("id") == group_id), None
                )
                lock_info = {}
                for lock_key, lock in list(STAGE_LOCKS.items()):
                    if lock["expiresAt"] <= datetime.now(timezone.utc).timestamp():
                        del STAGE_LOCKS[lock_key]
                    elif lock_key[0] == group_id:
                        lock_info[lock_key[1]] = {
                            "owner": lock["owner"],
                            "expiresAt": lock["expiresAt"],
                        }
            return (
                self.send_json(200, {"group": group, "locks": lock_info})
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
            class_no = str(data.get("classNo", "")).strip()[:3]
            student_no = str(data.get("studentNo", "")).strip()[:3]
            group_no = str(data.get("groupNo", "")).strip()[:3]
            if not name or experiment not in {"combustion", "temperature", "light"}:
                return self.send_json(
                    400, {"error": "모둠 이름과 실험 주제를 확인해 주세요."}
                )
            if (
                not class_no.isdigit()
                or not student_no.isdigit()
                or not group_no.isdigit()
            ):
                return self.send_json(
                    400, {"error": "반, 번호, 모둠 번호를 숫자로 입력해 주세요."}
                )
            with DATA_LOCK:
                groups = load_groups()
                existing = next(
                    (
                        g
                        for g in reversed(groups)
                        if g.get("classNo", "").casefold() == class_no.casefold()
                        and g.get("groupNo", "").casefold() == group_no.casefold()
                        and g.get("experiment") == experiment
                    ),
                    None,
                )
                if existing and not data.get("forceNew"):
                    return self.send_json(200, {"existing": True, "group": existing})
                group = {
                    "id": str(uuid.uuid4()),
                    "name": name,
                    "classNo": class_no,
                    "groupNo": group_no,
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
        if path == "/api/coach":
            group = data.get("group")
            action = data.get("action", "answer")
            if not isinstance(group, dict) or action not in {"start", "answer"}:
                return self.send_json(400, {"error": "탐구 기록을 확인해 주세요."})
            try:
                answer = ask_upstage(group, action)
            except RuntimeError as error:
                return self.send_json(502, {"error": str(error)})
            return self.send_json(200, {"answer": answer})
        if path == "/api/conclusion-review":
            group = data.get("group")
            conclusion = data.get("conclusion")
            if not isinstance(group, dict) or not isinstance(conclusion, dict):
                return self.send_json(400, {"error": "결론 입력 내용을 확인해 주세요."})
            try:
                review = ask_conclusion_review(group, conclusion)
            except RuntimeError as error:
                return self.send_json(502, {"error": str(error)})
            return self.send_json(200, review)
        if path.startswith("/api/groups/") and path.endswith("/lock"):
            group_id = unquote(path.split("/")[-2])
            stage = str(data.get("stage", ""))[:32]
            owner = str(data.get("owner", ""))[:80]
            token = str(data.get("token", ""))[:128]
            if not stage or not owner:
                return self.send_json(
                    400, {"error": "작성자와 진행 단계를 확인해 주세요."}
                )
            now_epoch = datetime.now(timezone.utc).timestamp()
            lock_key = (group_id, stage)
            with DATA_LOCK:
                groups = load_groups()
                group = next(
                    (item for item in groups if item.get("id") == group_id), None
                )
                if not group:
                    return self.send_json(404, {"error": "모둠 기록을 찾을 수 없어요."})
                current = STAGE_LOCKS.get(lock_key)
                if current and current["expiresAt"] <= now_epoch:
                    del STAGE_LOCKS[lock_key]
                    current = None
                if current and current["token"] != token:
                    return self.send_json(
                        409,
                        {
                            "error": "다른 학생이 이 단계를 작성 중이에요.",
                            "owner": current["owner"],
                            "expiresAt": current["expiresAt"],
                            "group": group,
                        },
                    )
                active_token = (
                    token
                    if current and current["token"] == token
                    else secrets.token_urlsafe(24)
                )
                STAGE_LOCKS[lock_key] = {
                    "owner": owner,
                    "token": active_token,
                    "expiresAt": now_epoch + STAGE_LOCK_TTL,
                }
                group.setdefault("stageWriters", {})[stage] = owner
                group["updatedAt"] = now()
                save_groups(groups)
            return self.send_json(
                200,
                {"token": active_token, "expiresIn": STAGE_LOCK_TTL, "group": group},
            )
        return self.send_json(404, {"error": "요청한 주소를 찾을 수 없어요."})

    def do_DELETE(self):
        path = urlparse(self.path).path
        if path.startswith("/api/groups/") and path.endswith("/lock"):
            group_id = unquote(path.split("/")[-2])
            data = self.read_json() or {}
            stage = str(data.get("stage", ""))[:32]
            token = str(data.get("token", ""))[:128]
            lock_key = (group_id, stage)
            with DATA_LOCK:
                current = STAGE_LOCKS.get(lock_key)
                if current and secrets.compare_digest(current["token"], token):
                    del STAGE_LOCKS[lock_key]
            return self.send_json(200, {"released": True})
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
                "classNo",
                "groupNo",
                "firstConclusion",
                "finalConclusion",
                "sensorData",
                "graphData",
                "graphObservation",
                "changeDirection",
                "changeDirections",
                "conclusionParts",
                "activeDraft",
                "stageWriters",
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
