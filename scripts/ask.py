"""터미널에서 규정 에이전트에 질문한다.  python scripts/ask.py "질문"  (인자 없으면 반복 입력)"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from rule_agent.agent import ask  # noqa: E402

LOG = ROOT / "logs" / "answers.jsonl"


def show(r: dict) -> None:
    print("\n" + "=" * 60)
    if r["mode"] == "judge":
        print(f"판정: {r['verdict']}")
    print(r["answer"])
    if r["calculation"]:
        print("\n[계산] " + " / ".join(f"{c.get('식')} ({c.get('설명', '')})" for c in r["calculation"]))
    if r["missing_info"]:
        print("[추가로 필요한 정보] " + ", ".join(r["missing_info"]))
    print("\n[근거]")
    for c in r["citations"]:
        print(f" - {c['법령명']} {c['항목']}({c['제목']}) · {c['시행일자'][:4]}.{c['시행일자'][4:6]}.{c['시행일자'][6:]} 시행본"
              f" · {c['구분']}" + (f" · {c['개정표시']}" if c['개정표시'] else ""))
    status = "검증 통과" if r["verified"] else "검증 미통과: " + " / ".join(r["unresolved_problems"])
    print(f"\n[{status} · 작성 {r['attempts']}회" + (" · 담당자 확인 필요]" if r["needs_human"] else "]"))


def run(q: str) -> None:
    t = time.time()
    r = ask(q)
    r["elapsed_sec"] = round(time.time() - t, 1)
    show(r)
    print(f"(소요 {r['elapsed_sec']}초)")
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"time": datetime.now().isoformat(timespec="seconds"), **r}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run(" ".join(sys.argv[1:]))
    else:
        while True:
            q = input("\n질문 (끝내려면 엔터): ").strip()
            if not q:
                break
            run(q)
