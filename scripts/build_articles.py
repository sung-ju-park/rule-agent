"""내려받은 규정 JSON을 조문·별표 단위로 정리한다.

입력: data/raw/index.json, data/raw/<규정>/<시행일>_<MST>.json
출력:
  data/processed/articles.jsonl   버전별 조문 (검색·답변 근거용)
  data/processed/annexes.jsonl    버전별 별표 (금액표 등)
  data/processed/history.json     조문마다 내용이 바뀐 시점 목록 (신구 비교용)
"""
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "processed"


def as_list(x):
    if x is None:
        return []
    return [x] if isinstance(x, dict) else list(x)


def text(x) -> str:
    """API가 문자열·리스트·중첩 리스트를 섞어 주므로 한 줄씩 펴서 합친다."""
    if x is None:
        return ""
    if isinstance(x, str):
        return x.strip()
    return "\n".join(t for t in (text(i) for i in x) if t)


def article_id(jo: dict) -> str:
    n = f"제{jo['조문번호']}조"
    if jo.get("조문가지번호"):
        n += f"의{jo['조문가지번호']}"
    return n


def article_body(jo: dict) -> str:
    lines = [text(jo.get("조문내용"))]
    for hang in as_list(jo.get("항")):
        if hang.get("항내용"):
            lines.append(text(hang["항내용"]))
        for ho in as_list(hang.get("호")):
            lines.append(text(ho.get("호내용")))
            for mok in as_list(ho.get("목")):
                lines.append(text(mok.get("목내용")))
    return "\n".join(l for l in lines if l)


def norm_for_compare(s: str) -> str:
    # 개정 표시(<개정 2020. 1. 1.>)와 공백 차이는 내용 변경으로 보지 않는다
    s = re.sub(r"<img[^>]*>|</img>", "", s)
    s = re.sub(r"■[^\n]*\[별표[^\]]*\]", "", s)  # 별표 머리글(개정일 포함)
    s = re.sub(r"[\u2500-\u257f]", "", s)  # 표 테두리 문자
    s = s.replace("아니하", "않").replace("아니한", "않은")  # 일괄 표현 정비는 내용 변경으로 보지 않음
    s = re.sub(r"<(개정|신설|전문개정|본조신설)[^>]*>", "", s)
    s = re.sub(r"\[(개정|신설|전문개정|본조신설|제목개정)[^\]]*\]", "", s)
    return re.sub(r"\s+", "", s)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = json.loads((RAW / "index.json").read_text(encoding="utf-8"))
    articles, annexes = [], []
    for v in index:
        law = json.loads((ROOT / v["파일"]).read_text(encoding="utf-8"))["법령"]
        meta = {"법령명": v["법령명"], "MST": v["MST"], "시행일자": v["시행일자"],
                "공포일자": v["공포일자"], "제개정구분": v["제개정구분"],
                "현행": v["현행연혁"] == "현행"}
        chapter = ""
        for jo in as_list(law["조문"]["조문단위"]):
            if jo.get("조문여부") == "전문":  # 장·절 제목
                chapter = text(jo.get("조문내용"))
                continue
            body = article_body(jo)
            aid = article_id(jo)
            articles.append({**meta, "조문": aid, "조문제목": jo.get("조문제목", ""),
                             "장": chapter, "개정표시": text(jo.get("조문참고자료")),
                             "삭제": bool(re.match(r"^제\d+조(의\d+)?\s*삭제", body)),
                             "본문": body, "id": f"{v['법령명']}|{v['시행일자']}|{v['MST']}|{aid}"})
        for b in as_list((law.get("별표") or {}).get("별표단위")):
            if b.get("별표구분") and b["별표구분"] != "별표":
                continue
            no = f"별표 {int(b['별표번호'])}" + (f"의{int(b['별표가지번호'])}" if b.get("별표가지번호") and b["별표가지번호"] != "00" else "")
            annexes.append({**meta, "별표": no, "별표제목": b.get("별표제목", ""),
                            "본문": text(b.get("별표내용")),
                            "id": f"{v['법령명']}|{v['시행일자']}|{v['MST']}|{no}"})

    # 조문별 변경 시점: 이전 버전과 내용이 달라진 시행일만 남긴다
    history = defaultdict(list)
    for kind, rows, key in (("조문", articles, "조문"), ("별표", annexes, "별표")):
        last = {}
        for r in sorted(rows, key=lambda r: (r["시행일자"], r["MST"])):
            k = (r["법령명"], r[key])
            h = hashlib.md5(norm_for_compare(r["본문"]).encode()).hexdigest()
            if last.get(k) != h:
                history[f"{r['법령명']}|{r[key]}"].append(
                    {"시행일자": r["시행일자"], "MST": r["MST"], "id": r["id"],
                     "구분": "최초 수집" if k not in last else "내용 변경"})
                last[k] = h

    with open(OUT / "articles.jsonl", "w", encoding="utf-8") as f:
        for r in articles:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(OUT / "annexes.jsonl", "w", encoding="utf-8") as f:
        for r in annexes:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    (OUT / "history.json").write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")

    cur = [a for a in articles if a["현행"]]
    changed = sum(1 for h in history.values() if len(h) > 1)
    print(f"조문 {len(articles)}개 (현행 {len(cur)}개), 별표 {len(annexes)}개, "
          f"2015년 이후 한 번 이상 바뀐 조문·별표 {changed}개")


if __name__ == "__main__":
    main()
