"""LLM 호출. Gemini(기본)와 Ollama(로컬)를 .env의 LLM_BACKEND로 바꿔 쓴다.
항상 JSON으로 답하게 하고 dict로 돌려준다."""
import json
import re
import time
import urllib.error
import urllib.request

from . import config


class LLMError(RuntimeError):
    pass


class QuotaExceeded(LLMError):
    """하루 사용 한도 초과 — 기다려도 오늘은 풀리지 않음"""


_last_call: dict[str, float] = {}
_exhausted: set[str] = set()   # 오늘 하루 한도를 다 쓴 모델
CALLS: list[str] = []          # 이번 질문에서 실제로 쓴 모델 기록


def _throttle(model: str) -> None:
    """무료 등급 분당 한도에 걸리지 않게 모델별 호출 간격을 둔다."""
    gap = float(config.get("LLM_MIN_INTERVAL_LITE", "4.5") if "lite" in model
                else config.get("LLM_MIN_INTERVAL", "7"))
    wait = _last_call.get(model, 0) + gap - time.time()
    if wait > 0:
        time.sleep(wait)
    _last_call[model] = time.time()


def _post(url: str, body: dict, headers: dict, timeout: int = 60) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json", **headers})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", "ignore")
            if e.code == 429 and re.search(r"PerDay|per day", msg, re.I):
                raise QuotaExceeded(msg[:200])
            if e.code in (429, 500, 503) and attempt < 3:  # 분당 한도·일시 오류는 기다렸다가 다시
                m = re.search(r'"retryDelay":\s*"(\d+)', msg)
                if e.code == 429:
                    print(f"  (분당 호출 한도 — {int(m.group(1)) + 1 if m else 15 * (attempt + 1)}초 기다렸다가 다시 시도)")
                time.sleep(min(int(m.group(1)) + 1 if m else 15 * (attempt + 1), float(config.get("LLM_MAX_WAIT", "60"))))
                continue
            msg = msg[:300]
            raise LLMError(f"HTTP {e.code}: {msg}")
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            # 응답 지연·연결 끊김은 잠깐 쉬고 다시 시도, 그래도 안 되면 LLMError로 넘겨 담당자 확인 처리
            if attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            raise LLMError(f"네트워크 오류: {e}")


def _parse(text: str) -> dict:
    text = text.strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise LLMError("JSON 응답이 아닙니다: " + text[:200])
    return json.loads(m.group(0))


def chat_json(system: str, user: str, model: str | None = None, temperature: float = 0.1) -> dict:
    backend = config.get("LLM_BACKEND", "gemini")
    if backend == "ollama":
        res = _post("http://localhost:11434/api/chat",
                    {"model": model or config.get("OLLAMA_MODEL", "qwen2.5:7b"), "format": "json",
                     "stream": False, "options": {"temperature": temperature},
                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
                    {}, timeout=600)
        return _parse(res["message"]["content"])
    key = config.get("GEMINI_API_KEY")
    if not key:
        raise LLMError(".env에 GEMINI_API_KEY가 없습니다.")
    # 쉼표로 여러 모델을 적으면, 앞 모델이 하루 한도를 다 썼을 때 다음 모델로 넘어간다
    models = [m.strip() for m in (model or config.get("GEMINI_MODEL", "gemini-3.5-flash-lite")).split(",") if m.strip()]
    for m in models:
        if m in _exhausted:
            continue
        _throttle(m)
        try:
            res = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                        {"systemInstruction": {"parts": [{"text": system}]},
                         "contents": [{"role": "user", "parts": [{"text": user}]}],
                         "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"}},
                        {"x-goog-api-key": key})
        except QuotaExceeded:
            _exhausted.add(m)
            print(f"  ({m} 오늘 한도 소진 → 다음 모델로 전환)")
            continue
        except LLMError as e:
            if "HTTP 404" in str(e):  # 목록에는 있지만 이 계정에서 못 쓰는 모델
                _exhausted.add(m)
                print(f"  ({m} 사용 불가 → 다음 모델로 전환)")
                continue
            raise
        CALLS.append(m)
        try:
            return _parse(res["candidates"][0]["content"]["parts"][0]["text"])
        except (KeyError, IndexError):
            raise LLMError("빈 응답: " + json.dumps(res, ensure_ascii=False)[:300])
    raise QuotaExceeded("설정한 모델 모두 오늘 한도 소진: " + ", ".join(models))
