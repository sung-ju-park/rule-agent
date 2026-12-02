"""웹 화면: 질문·신청 판정 + 근거 원문 보기 + 담당자 최종 확인 기록.

실행: uvicorn rule_agent.web:app --port 8000
"""
import json
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .agent import ask, index

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / "logs"
app = FastAPI(title="사내 규정 AX 에이전트")


class Question(BaseModel):
    question: str


class Review(BaseModel):
    question: str
    answer: str
    verdict: str
    decision: str          # 승인 / 수정 필요
    comment: str = ""
    citations: list = []


def _append(name: str, row: dict) -> None:
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / name, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **row}, ensure_ascii=False) + "\n")


@app.get("/")
def home():
    # 화면 파일을 고쳤을 때 브라우저가 예전 화면을 쓰지 않도록 캐시를 끈다
    return FileResponse(Path(__file__).parent / "static" / "index.html", headers={"Cache-Control": "no-store"})


@app.post("/api/ask")
def api_ask(q: Question):
    if not q.question.strip():
        raise HTTPException(400, "질문을 입력해 주세요.")
    r = ask(q.question.strip())
    _append("answers.jsonl", r)
    return r


@app.get("/api/item")
def api_item(id: str):
    """근거 원문과 그 조문·별표의 변경 이력"""
    ix = index()
    r = ix.by_id.get(id)
    if not r:
        raise HTTPException(404, "근거를 찾을 수 없습니다.")
    item = r.get("조문") or r.get("별표")
    return {"법령명": r["법령명"], "항목": item, "제목": r.get("조문제목") or r.get("별표제목"),
            "시행일자": r["시행일자"], "본문": r["본문"],
            "변경이력": [h["시행일자"] for h in ix.changes(r["법령명"], item)]}


@app.get("/api/impact")
def api_impact(as_of: str = ""):
    """지금까지 한 답변(logs/answers.jsonl)을 기준일(기본 오늘)의 규정과 비교해 다시 봐야 할 답을 고른다."""
    from datetime import date
    from .impact import assess
    as_of = as_of or date.today().strftime("%Y%m%d")
    f = LOGS / "answers.jsonl"
    rows = []
    if f.exists():
        seen = set()
        for line in f.read_text(encoding="utf-8").splitlines()[::-1]:  # 최근 답변 우선, 같은 질문은 한 번만
            r = json.loads(line)
            if r["question"] in seen or not r.get("citations"):
                continue
            seen.add(r["question"])
            ans = {"question": r["question"], "answer": r["answer"], "as_of": r["as_of"],
                   "citations": [c["id"] for c in r["citations"]], "evidence_ids": r.get("evidence_ids", [])}
            a = assess(index(), ans, as_of)
            ver = max(c["id"].split("|")[1] for c in r["citations"])  # 답이 근거로 쓴 시행본
            rows.append({"question": r["question"], "answered_as_of": r["as_of"], "version": ver, "answer": r["answer"][:200],
                         "time": r.get("time", ""), "verdict": r.get("verdict"), "mode": r.get("mode"), **a})
    order = {"높음": 0, "중간": 1, "낮음": 2, "없음": 3}
    rows.sort(key=lambda x: order[x["위험도"]])
    return {"as_of": as_of, "rows": rows}


@app.get("/api/alerts")
def api_alerts():
    """개정 자동 감시(scripts/watch_revisions.py)가 남긴 가장 최근 알림"""
    f = ROOT / "data" / "alerts.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


@app.get("/api/meta")
def api_meta():
    """화면 머리말용: 보유 데이터 범위와 마지막 수집 시각"""
    ix = index()
    idx = ROOT / "data" / "raw" / "index.json"
    laws = []
    for law, vs in sorted(ix.versions.items()):
        dates = sorted(v[0] for v in vs)
        laws.append({"법령명": law, "현행": dates[-1], "처음": dates[0], "버전수": len(dates)})
    return {"laws": laws, "collected": datetime.fromtimestamp(idx.stat().st_mtime).isoformat(timespec="minutes")
            if idx.exists() else None}


@app.get("/api/timeline")
def api_timeline(id: str):
    """인용한 조문·별표의 시행본 타임라인: 법령의 모든 시행일 중 이 항목 내용이 바뀐 날"""
    ix = index()
    r = ix.by_id.get(id)
    if not r:
        raise HTTPException(404, "근거를 찾을 수 없습니다.")
    item = r.get("조문") or r.get("별표")
    hist = ix.changes(r["법령명"], item)
    changed = {h["시행일자"]: h["id"] for h in hist}
    dates = sorted({v[0] for v in ix.versions[r["법령명"]]})
    return {"법령명": r["법령명"], "항목": item, "기준": r["시행일자"],
            "points": [{"date": d, "changed": d in changed, "id": changed.get(d)} for d in dates],
            "changes": [{"date": h["시행일자"], "id": h["id"], "prev": hist[i - 1]["id"] if i else None}
                        for i, h in enumerate(hist)]}


@app.get("/api/diff")
def api_diff(a: str, b: str):
    """두 시행본 사이에서 바뀐 줄만 골라, 줄 안에서는 낱말 단위로 삭제·추가를 표시한다."""
    import difflib
    import re
    ix = index()
    ra, rb = ix.by_id.get(a), ix.by_id.get(b)
    if not (ra and rb):
        raise HTTPException(404, "비교할 버전을 찾을 수 없습니다.")

    def lines(t):
        t = re.sub(r"<(개정|신설|전문개정|본조신설)[^>]*>|\[(개정|신설|전문개정|본조신설|제목개정)[^\]]*\]|<img[^>]*>|</img>", "", t)
        out = []
        for l in t.split("\n"):
            l = re.sub(r"\s+", " ", re.sub(r"[\u2500-\u257f]", " ", l)).strip()
            if l:
                out.append(l)
        return out

    tok = lambda t: re.findall(r"\s+|[^\s]+", t)
    la, lb = lines(ra["본문"]), lines(rb["본문"])
    hunks = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, la, lb, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        x, y = tok(" ".join(la[i1:i2])), tok(" ".join(lb[j1:j2]))
        old, new = [], []
        for o2, a1, a2, b1, b2 in difflib.SequenceMatcher(None, x, y, autojunk=False).get_opcodes():
            if o2 == "equal":
                old.append({"t": "same", "s": "".join(x[a1:a2])})
                new.append({"t": "same", "s": "".join(y[b1:b2])})
            else:
                if a2 > a1:
                    old.append({"t": "del", "s": "".join(x[a1:a2])})
                if b2 > b1:
                    new.append({"t": "add", "s": "".join(y[b1:b2])})
        if "".join(p["s"] for p in old if p["t"] != "same").strip() or "".join(p["s"] for p in new if p["t"] != "same").strip():
            hunks.append({"old": old, "new": new})
    return {"from": ra["시행일자"], "to": rb["시행일자"], "hunks": hunks}


@app.post("/api/alerts/ack")
def api_alerts_ack():
    """담당자가 알림을 확인하면 배너를 내린다 (다음 개정 감지 때 새 알림으로 다시 뜸)"""
    f = ROOT / "data" / "alerts.json"
    if f.exists():
        a = json.loads(f.read_text(encoding="utf-8"))
        a["확인"] = datetime.now().isoformat(timespec="seconds")
        f.write_text(json.dumps(a, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True}


@app.post("/api/review")
def api_review(rv: Review):
    _append("reviews.jsonl", rv.model_dump())
    return {"ok": True}
