"""Gemini 키가 작동하는지, 어떤 모델을 쓸 수 있는지 확인한다."""
import json
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
key = next((l.split("=", 1)[1].strip() for l in (ROOT / ".env").read_text(encoding="utf-8").splitlines()
            if l.startswith("GEMINI_API_KEY=")), "")
print(f"키 형식: {key[:3]}... (길이 {len(key)})")
BASE = "https://generativelanguage.googleapis.com/v1beta"


def call(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")[:400]


code, res = call(f"{BASE}/models?pageSize=200")
print("모델 목록 응답:", code)
if code != 200:
    print(res)
else:
    names = [m["name"].split("/")[-1] for m in res.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    flash = [n for n in names if "flash" in n]
    print("사용 가능한 flash 모델:", ", ".join(flash[:15]))
    emb = [m["name"].split("/")[-1] for m in res.get("models", []) if "embed" in m["name"]]
    print("임베딩 모델:", ", ".join(emb[:5]))
    model = next((n for n in flash if "lite" in n), flash[0] if flash else names[0])
    code, res = call(f"{BASE}/models/{model}:generateContent",
                     {"contents": [{"parts": [{"text": "한 단어로만 답해: 대한민국 수도는?"}]}]})
    print(f"테스트 호출({model}):", code,
          res["candidates"][0]["content"]["parts"][0]["text"].strip() if code == 200 else res)
    (ROOT / "data" / "gemini_models.json").write_text(json.dumps({"flash": flash, "embed": emb}, ensure_ascii=False), encoding="utf-8")
