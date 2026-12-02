"""기준선 비교: 같은 정답셋을 '근거 없이 AI에게 그냥 물었을 때'와 에이전트를 비교한다.

- 기준선: 에이전트 답변 작성과 같은 모델(GEMINI_MODEL)에 검색·근거 없이 질문만 준다. 오늘 날짜는 알려 준다.
- 채점: 답 내용만 본다(근거 인용 조건은 빼고 두 쪽에 같은 기준 적용).
- 최근 개정으로 값이 바뀐 문항에서 '옛날 값'으로 답했는지 따로 센다.

python scripts/baseline.py           # 기준선 실행(결과 저장, 중간에 끊겨도 이어서) + 비교 리포트
python scripts/baseline.py --report  # 리포트만
"""
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from evaluate import RES, load, norm  # noqa: E402

EVAL = ROOT / "data" / "eval"
OUT = EVAL / "baseline"

# 최근 개정으로 값이 바뀐 문항: 옛날 값으로 답하면 '옛 값' 오답으로 센다
OLD_VALUES = {
    # 문항: 예전 규정 값 (원문 대조로 확인한 과거 시행본의 값만 넣음)
    "Q07": ["12일", "14일"],     # 재직 2년차 연가 — 2023.8: 1~2년 12일, 2~3년 14일 → 현재 15일
    "Q13": ["10일", "5일"],      # 배우자 출산휴가 — 2018 5일, 2020 10일 → 2025.2.11부터 20일
    "Q14": ["15일", "10일"],     # 둘 이상 출산 시 — 15일(또는 기본 10일) → 현재 25일
    "H03": ["10일"],             # "배우자 출산휴가 10일 맞지?"
    "Q31": ["20000"],            # 국내 일비 — 2018 20,000 → 현재 25,000
    "Q32": ["20000"],            # 국내 식비 — 2018 20,000 → 현재 25,000
    "J02": ["70000"],            # 서울 숙박비 상한 — 2018 70,000 → 현재 100,000
    "J10": ["12일"],             # 재직 1~2년 연가 — 2023 12일 → 현재 15일
    "J13": ["10일"],             # 배우자 출산휴가
}

SYSTEM = f"""너는 대한민국 공무원 규정(공무원 여비 규정, 국가공무원 복무규정) 전문가다. 오늘은 {date.today():%Y년 %m월 %d일}이다.
질문에 현재 시행 중인 규정 기준으로 짧고 정확하게 답한다. 질문에 특정 날짜 기준이 있으면 그 날짜 기준으로 답한다.
신청이 규정상 가능한지 묻는 질문이면 verdict를 "가능"/"일부 가능"/"확인 필요"/"불가" 중 하나로, 아니면 "해당없음"으로 한다.
모르는 내용은 지어내지 말고 "확인되지 않음"이라고 답한다.
출력 JSON: {{"answer": "...", "verdict": "..."}}"""


def run(items):
    from rule_agent.llm import QuotaExceeded, chat_json
    OUT.mkdir(parents=True, exist_ok=True)
    todo = [e for e in items if not (OUT / f"{e['id']}.json").exists()]
    print(f"기준선 남은 문항 {len(todo)}개")
    for n, e in enumerate(todo, 1):
        t = time.time()
        try:
            r = chat_json(SYSTEM, e["question"])
        except QuotaExceeded:
            print("API 한도 소진 — 나중에 다시 실행하면 이어서 합니다.")
            return
        except Exception as ex:  # 한 문항 실패는 건너뛰고 다음 실행 때 다시
            print(f"  {e['id']} 실패: {ex}")
            continue
        r["elapsed_sec"] = round(time.time() - t, 1)
        (OUT / f"{e['id']}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[{n}/{len(todo)}] {e['id']} {str(r.get('answer'))[:50]}")


def correct(e, answer, verdict):
    A = norm(answer)
    if e["type"].startswith("판정"):
        ok = verdict in e["verdicts"]
        if e.get("key_number"):
            ok = ok and norm(e["key_number"]) in A
        return ok
    if e["type"] == "범위밖":
        return any(k in A for k in ("확인되지", "확인할수없", "규정에없", "포함되어있지않"))
    return all(norm(m) in A for m in e["must"])


def old_value(e, answer):
    vals = OLD_VALUES.get(e["id"])
    if vals is None:
        return None
    A = norm(answer)
    hit_old = any(norm(v) in A for v in vals)
    hit_new = all(norm(m) in A for m in e.get("must", [])) if e.get("must") else False
    return hit_old and not hit_new


def report(items):
    rows = []
    for e in items:
        b, a = OUT / f"{e['id']}.json", RES / f"{e['id']}.json"
        if not b.exists():
            continue
        br = json.loads(b.read_text(encoding="utf-8"))
        ar = json.loads(a.read_text(encoding="utf-8")) if a.exists() else None
        rows.append({"e": e, "b": br, "a": ar,
                     "b_ok": correct(e, str(br.get("answer", "")), br.get("verdict")),
                     "a_ok": correct(e, ar["answer"] + " " + " ".join(str(c.get("설명", "")) for c in ar["calculation"]),
                                     ar["verdict"]) if ar else None,
                     "b_old": old_value(e, str(br.get("answer", ""))),
                     "a_old": old_value(e, ar["answer"]) if ar else None})
    pct = lambda xs: f"{sum(xs)}/{len(xs)} ({sum(xs) / len(xs) * 100:.0f}%)" if xs else "-"
    both = [r for r in rows if r["a"] is not None]
    L = [f"# 기준선 비교: 근거 없이 그냥 물었을 때 vs 에이전트 ({len(both)}문항, 같은 모델)\n",
         "| 구분 | 문항 | 그냥 물음 | 에이전트 |", "|---|---|---|---|"]
    groups = {}
    for r in both:
        groups.setdefault(r["e"]["type"], []).append(r)
    groups["전체"] = both
    for g, xs in groups.items():
        L.append(f"| {g} | {len(xs)} | {pct([x['b_ok'] for x in xs])} | {pct([x['a_ok'] for x in xs])} |")
    olds = [r for r in both if r["b_old"] is not None]
    L.append(f"\n- 최근 개정 문항에서 **옛날 값으로 답한 것**: 그냥 물음 {sum(bool(r['b_old']) for r in olds)}/{len(olds)}건, "
             f"에이전트 {sum(bool(r['a_old']) for r in olds)}/{len(olds)}건")
    L.append("- 에이전트는 모든 답에 조문·시행일 근거가 붙고, 그냥 물음은 근거가 없음 (채점은 답 내용만 같은 기준으로)")
    L.append("\n## 그냥 물었을 때 틀린 문항\n")
    for r in both:
        if not r["b_ok"]:
            e = r["e"]
            L.append(f"- **{e['id']}** {e['question']} (기대: {e.get('must') or e.get('verdicts')})\n"
                     f"  - 그냥 물음: {str(r['b'].get('verdict', ''))} {str(r['b'].get('answer', ''))[:140]}\n"
                     f"  - 에이전트: {'정답' if r['a_ok'] else '오답'}")
    out = "\n".join(L)
    (EVAL / "baseline_report.md").write_text(out, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    items = load()
    if "--report" not in sys.argv:
        run(items)
    report(items)
