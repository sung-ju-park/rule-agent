"""정답셋으로 에이전트를 평가한다. 결과는 문항별로 저장되므로 중간에 끊겨도 다시 실행하면 이어서 한다.

python scripts/evaluate.py          # 전체 실행 후 리포트
python scripts/evaluate.py --report # 저장된 결과로 리포트만
"""
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
EVAL = ROOT / "data" / "eval"
# 결과 폴더: .env의 EVAL_RUN (조건을 바꿔 처음부터 다시 돌릴 때 새 폴더로)
sys.path.insert(0, str(ROOT))
from rule_agent import config as _cfg  # noqa: E402
RES = EVAL / _cfg.get("EVAL_RUN", "results")


def norm(s: str) -> str:
    s = re.sub(r"(\d+)\s*만\s*(?=원)", lambda m: str(int(m.group(1)) * 10000), s or "")
    return re.sub(r"[\s,]", "", s)


def load():
    items = []
    for f in ("qa", "judge", "hard"):
        if (EVAL / f"{f}.jsonl").exists():
            items += [json.loads(l) for l in open(EVAL / f"{f}.jsonl", encoding="utf-8")]
    return items


def run_all(items):
    from rule_agent.agent import ask
    from rule_agent.llm import QuotaExceeded
    RES.mkdir(parents=True, exist_ok=True)
    def done(e):  # 한도 오류가 섞인 결과는 다시 돌린다
        f = RES / f"{e['id']}.json"
        if not f.exists():
            return False
        t = f.read_text(encoding="utf-8")
        stale = ("HTTP 429", "검수 호출 실패", "판정 값이 올바르지 않음: 해당없음")  # 고친 버그로 생긴 결과는 다시 돌림
        return not any(x in t for x in stale)
    todo = [e for e in items if not done(e)]
    print(f"남은 문항 {len(todo)}개 / 전체 {len(items)}개")
    for n, e in enumerate(todo, 1):
        q = e["question"] + (f" ({e['as_of'][:4]}년 {int(e['as_of'][4:6])}월 {int(e['as_of'][6:])}일 기준)"
                             if e.get("as_of") and "기준" not in e["question"] else "")
        t = time.time()
        try:
            r = ask(q, strict_quota=True)
        except QuotaExceeded:
            print("\n오늘 API 사용 한도를 다 썼습니다. 내일 다시 실행하면 이어서 진행합니다.")
            return False
        r["elapsed_sec"] = round(time.time() - t, 1)
        if "HTTP 429" in r["answer"] or "HTTP 429" in " ".join(r["unresolved_problems"] + r["log"]):
            print("\nAPI 사용 한도에 걸렸습니다. 잠시 뒤 다시 실행하면 이어서 진행합니다.")
            return False
        (RES / f"{e['id']}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[{n}/{len(todo)}] {e['id']} {r['verdict'] if e['type'].startswith('판정') else ''} "
              f"검증={'통과' if r['verified'] else '미통과'} 작성{r['attempts']}회 {r['elapsed_sec']}초")
        time.sleep(1)
    return True


def cited_keys(r):
    return {f"{c['법령명']}|{c['항목']}" for c in r["citations"]}


def score(e, ans, verdict, cited, evidence_ids):
    """한 문항 채점 (최종 답과 첫 초안에 같은 기준 적용)"""
    s = {"근거포함": all(any(i.split("|")[0] == g.split("|")[0] and i.split("|")[3] == g.split("|")[1]
                         for i in evidence_ids) for g in e["gold"]) if e["gold"] else None,
         "근거인용": all(g in cited for g in e["gold"]) if e["gold"] else None}
    A = norm(ans)
    if e["type"].startswith("판정"):
        s["판정"] = verdict in e["verdicts"]
        s["핵심숫자"] = norm(e["key_number"]) in A if e.get("key_number") else None
        s["정답"] = s["판정"] and s["근거인용"] and (s["핵심숫자"] is not False)
    elif e["type"] == "범위밖":
        s["정답"] = "확인되지" in A or "확인할수없" in A or "규정에없" in A or "포함되어있지않" in A
    else:
        s["정답"] = all(norm(m) in A for m in e["must"]) and s["근거인용"]
    return s


def report(items):
    rows = []
    for e in items:
        f = RES / f"{e['id']}.json"
        if not f.exists():
            continue
        r = json.loads(f.read_text(encoding="utf-8"))
        fin = score(e, r["answer"] + " " + " ".join(str(c.get("설명", "")) for c in r["calculation"]),
                    r["verdict"], cited_keys(r), r["evidence_ids"])
        fd = r["first_draft"]
        first = score(e, fd["answer"], fd["verdict"], set(fd["cited"]), r["evidence_ids"])
        rows.append({"e": e, "r": r, "fin": fin, "first": first})
    if not rows:
        print("결과가 없습니다.")
        return
    pct = lambda xs: f"{sum(xs)}/{len(xs)} ({sum(xs) / len(xs) * 100:.0f}%)" if xs else "-"
    lines = [f"# 평가 결과 ({len(rows)}/{len(items)}문항)\n"]
    lines.append("| 구분 | 문항 | 검증 전(첫 초안) 정답 | 최종 정답 | 근거 검색 포함 | 근거 인용 | 검증 통과 | 담당자 확인 필요 |")
    lines.append("|---|---|---|---|---|---|---|---|")
    groups = {}
    for x in rows:
        groups.setdefault(x["e"]["type"], []).append(x)
    groups["기본 세트(Q·J)"] = [x for x in rows if not x["e"]["id"].startswith("H")]
    groups["어려운 세트(H)"] = [x for x in rows if x["e"]["id"].startswith("H")]
    groups["전체"] = rows
    for g, xs in groups.items():
        lines.append(f"| {g} | {len(xs)} | {pct([x['first']['정답'] for x in xs])} | {pct([x['fin']['정답'] for x in xs])} | "
                     f"{pct([x['fin']['근거포함'] for x in xs if x['fin']['근거포함'] is not None])} | "
                     f"{pct([x['fin']['근거인용'] for x in xs if x['fin']['근거인용'] is not None])} | "
                     f"{pct([x['r']['verified'] for x in xs])} | {pct([x['r']['needs_human'] for x in xs])} |")
    j = [x for x in rows if x["e"]["type"].startswith("판정")]
    if j:
        lines.append(f"\n- 판정 정확도: 첫 초안 {pct([x['first']['판정'] for x in j])} → 최종 {pct([x['fin']['판정'] for x in j])}")
    fixed = [x["e"]["id"] for x in rows if not x["first"]["정답"] and x["fin"]["정답"]]
    broke = [x["e"]["id"] for x in rows if x["first"]["정답"] and not x["fin"]["정답"]]
    lines.append(f"- 검증·재작성으로 고쳐진 문항: {len(fixed)}개 {fixed}")
    lines.append(f"- 재작성 후 오히려 틀린 문항: {len(broke)}개 {broke}")
    wrong_passed = [x["e"]["id"] for x in rows if not x["fin"]["정답"] and x["r"]["verified"] and not x["r"]["needs_human"]]
    lines.append(f"- 틀렸는데 검증을 통과해 담당자 확인 없이 나간 문항: {len(wrong_passed)}개 {wrong_passed}")
    from collections import Counter
    mu = Counter()
    for x in rows:
        mu.update(x["r"].get("models_used") or {})
    if mu:
        lines.append("- 사용 모델(호출 수): " + ", ".join(f"{m} {n}" for m, n in mu.most_common()))
    ts = [x["r"]["elapsed_sec"] for x in rows]
    lines.append(f"- 평균 응답 시간 {sum(ts) / len(ts):.1f}초, 평균 작성 횟수 {sum(x['r']['attempts'] for x in rows) / len(rows):.2f}회")
    lines.append("\n## 틀린 문항\n")
    for x in rows:
        if not x["fin"]["정답"]:
            e, r = x["e"], x["r"]
            lines.append(f"- **{e['id']}** {e['question']}\n  - 기대: {e.get('must') or e.get('verdicts')} / 근거 {e['gold']}\n"
                         f"  - 답: {r['verdict'] if e['type'].startswith('판정') else ''} {r['answer'][:150]}\n  - 인용: {sorted(cited_keys(r))} / 채점 {x['fin']}")
    out = "\n".join(lines)
    (EVAL / "report.md").write_text(out, encoding="utf-8")
    print(out)


if __name__ == "__main__":
    items = load()
    if "--report" not in sys.argv:
        run_all(items)
    report(items)
