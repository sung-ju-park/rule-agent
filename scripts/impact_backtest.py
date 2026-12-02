"""개정 영향 추적 백테스트.

2023.8.1 기준으로 에이전트가 실제로 답한 18건을 저장해 두고(답변 묶음),
그 뒤의 개정(~2026.10.2 시행본)을 적용했을 때 '다시 봐야 할 답'을 얼마나 골라내는지 잰다.
정답 라벨(답이 달라져야 하는지)은 data/impact/bank_questions.jsonl에 원문 대조로 미리 적어 둠.

python scripts/impact_backtest.py            # 답변 묶음 생성(LLM, 처음 한 번) + 분석
python scripts/impact_backtest.py --suggest  # '높음' 답변에 대해 새 기준 답변(수정안)까지 생성
"""
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rule_agent.agent import ask, index  # noqa: E402
from rule_agent.impact import assess  # noqa: E402
from rule_agent.llm import QuotaExceeded  # noqa: E402

D = ROOT / "data" / "impact"
# 기본: 2023.8.1 답변 → 오늘 (규칙을 다듬은 세트)
# --holdout: 2018.1.1 답변 → 2023.8.1 (규칙을 고정한 뒤 처음 돌려 보는 검증 세트, 라벨은 실행 전에 확정)
HOLDOUT = "--holdout" in sys.argv
OLD, NEW = ("20180101", "20230801") if HOLDOUT else ("20230801", date.today().strftime("%Y%m%d"))
PREFIX = "holdout_" if HOLDOUT else "bank_"


def build_bank(qs):
    f = D / f"{PREFIX}answers.jsonl"
    done = {json.loads(l)["id"]: json.loads(l) for l in open(f, encoding="utf-8")} if f.exists() else {}
    for q in qs:
        if q["id"] in done:
            continue
        try:
            r = ask(q["question"], as_of=OLD, skip_verify=True)
        except QuotaExceeded:
            print("오늘 API 한도 소진 — 내일 이어서 실행하세요.")
            break
        row = {"id": q["id"], "question": q["question"], "as_of": OLD, "answer": r["answer"],
               "citations": [c["id"] for c in r["citations"]], "evidence_ids": r["evidence_ids"]}
        done[q["id"]] = row
        with open(f, "a", encoding="utf-8") as w:
            w.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"  {q['id']} {OLD} 기준 답변 저장: {r['answer'][:60]}")
    return done


def main():
    qs = [json.loads(l) for l in open(D / f"{PREFIX}questions.jsonl", encoding="utf-8")]
    bank = build_bank(qs)
    ix = index()
    rows = []
    for q in qs:
        if q["id"] not in bank:
            continue
        a = assess(ix, bank[q["id"]], NEW)
        rows.append({**q, **a, "old_answer": bank[q["id"]]["answer"]})
    n, stale = len(rows), sum(r["stale"] for r in rows)
    hi = [r for r in rows if r["위험도"] == "높음"]
    caught = [r for r in hi if r["stale"]]
    missed = [r for r in rows if r["stale"] and r["위험도"] != "높음"]
    false_hi = [r for r in hi if not r["stale"]]
    naive = [r for r in rows if any(f["인용"] for f in r["근거변경"])]  # '인용 조문이 바뀌면 전부 재검토' 방식
    naive_caught = [r for r in naive if r["stale"]]

    L = [f"# 개정 영향 추적 백테스트 ({OLD[:4]}.{OLD[4:6]}.{OLD[6:]} 답변 {n}건 → {NEW[:4]}.{NEW[4:6]}.{NEW[6:]} 기준)\n",
         f"- 실제로 답이 달라져야 하는 답변: {stale}건 / {n}건",
         f"- **'높음'으로 잡아낸 것: {len(caught)}/{stale}건**, 놓친 것 {len(missed)}건 {[r['id'] for r in missed]}",
         f"- '높음'인데 실제로는 그대로인 것(오탐): {len(false_hi)}건 {[r['id'] for r in false_hi]}",
         f"- 단순 방식(인용 조문이 바뀌면 전부 재검토): 검토 {len(naive)}건 중 실제 변경 {len(naive_caught)}건 / "
         f"이 방식: 검토 {len(hi)}건 중 실제 변경 {len(caught)}건",
         f"- 위험도 분포: {dict(Counter(r['위험도'] for r in rows))}\n",
         "| ID | 질문 | 이전 사실 → 이후 | 정답 | 판정 | 사유 |", "|---|---|---|---|---|---|"]
    for r in rows:
        why = "; ".join(f"{f['항목']}: {f['사유']}" for f in r["근거변경"] if f["위험도"] == r["위험도"])[:120]
        ok = "✅" if (r["stale"] == (r["위험도"] == "높음")) else "❌"
        L.append(f"| {r['id']} | {r['question']} | {r['fact_2023']} → {r['fact_now']} | "
                 f"{'재확인' if r['stale'] else '유지'} | {r['위험도']} {ok} | {why} |")

    if "--suggest" in sys.argv:
        L.append("\n## '높음' 답변의 수정안 (현재 기준으로 다시 답변)\n")
        for r in hi:
            try:
                new = ask(r["question"], as_of=NEW, skip_verify=True)
            except QuotaExceeded:
                L.append("- (API 한도 소진으로 중단)")
                break
            L.append(f"- **{r['id']} {r['question']}**\n  - 예전 답({OLD}): {r['old_answer'][:160]}\n  - 새 답: {new['answer'][:160]}")
    out = "\n".join(L)
    (D / f"{PREFIX}report.md").write_text(out, encoding="utf-8")
    (D / f"{PREFIX}assessments.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
