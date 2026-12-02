"""규정 개정 자동 감시.

1) 법제처 API에서 두 규정의 버전 목록을 다시 받아, 처음 보는 버전(개정)이 있는지 본다.
2) 있으면 본문을 내려받아 조문 단위로 다시 정리한다.
3) 지금까지 한 답변(logs/answers.jsonl)을 새 버전 시행일 기준으로 점검한다.
   시행 예정인 개정이면 '시행되면 틀리게 될 답'을 미리 잡는다.
4) 다시 봐야 할 답이 있으면 윈도우 알림을 띄우고 data/alerts.json에 남긴다 (웹 화면 상단 배너).

python scripts/watch_revisions.py          # 실제 감시 (작업 스케줄러로 매일 실행)
python scripts/watch_revisions.py --demo   # 데모: 2023.8.1에 한 답변 18건에 그 뒤 개정을 적용
"""
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["PYTHONUTF8"] = "1"  # 작업 스케줄러에서 콘솔 없이 돌 때 한글 출력 오류 방지
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.path.insert(0, str(ROOT))
RAW_INDEX = ROOT / "data" / "raw" / "index.json"
ALERTS = ROOT / "data" / "alerts.json"
LOG = ROOT / "logs" / "watch.log"


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M}] {msg}"
    print(line)
    LOG.parent.mkdir(exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def known_versions() -> dict:
    if not RAW_INDEX.exists():
        return {}
    return {v["MST"]: v for v in json.loads(RAW_INDEX.read_text(encoding="utf-8"))}


def run(script: str) -> None:
    subprocess.run([sys.executable, str(ROOT / "scripts" / script)], check=True, cwd=ROOT)


def past_answers() -> list[dict]:
    f = ROOT / "logs" / "answers.jsonl"
    if not f.exists():
        return []
    seen, out = set(), []
    for line in f.read_text(encoding="utf-8").splitlines()[::-1]:  # 같은 질문은 가장 최근 답만
        r = json.loads(line)
        if r["question"] in seen or not r.get("citations"):
            continue
        seen.add(r["question"])
        out.append({"question": r["question"], "answer": r["answer"], "as_of": r["as_of"],
                    "citations": [c["id"] for c in r["citations"]], "evidence_ids": r.get("evidence_ids", [])})
    return out


def check(answers: list[dict], new_versions: list[dict]) -> dict:
    from rule_agent.impact import assess
    from rule_agent.search import RuleIndex
    ix = RuleIndex()
    target = max(v["시행일자"] for v in new_versions)
    flagged = []
    for a in answers:
        if a["as_of"] >= target:
            continue
        r = assess(ix, a, target)
        if r["위험도"] in ("높음", "중간"):
            top = [f for f in r["근거변경"] if f["위험도"] == r["위험도"]]
            flagged.append({"question": a["question"], "answered_as_of": a["as_of"], "answer": a["answer"][:200],
                            "위험도": r["위험도"], "사유": "; ".join(f"{f['법령명']} {f['항목']}: {f['사유']}" for f in top)})
    flagged.sort(key=lambda x: x["위험도"] != "높음")
    alert = {"time": datetime.now().isoformat(timespec="seconds"), "기준일": target,
             "새 버전": [{k: v.get(k) for k in ("법령명", "시행일자", "공포일자", "제개정구분")} for v in new_versions],
             "점검한 답변": len(answers), "높음": sum(f["위험도"] == "높음" for f in flagged),
             "중간": sum(f["위험도"] == "중간" for f in flagged), "목록": flagged}
    return alert


def notify(title: str, text: str) -> None:
    """윈도우 알림(풍선 도움말). 다른 OS에서는 콘솔 출력만."""
    if os.name != "nt":
        return
    ps = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
          "$n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Warning; "
          "$n.BalloonTipTitle = $env:RA_TITLE; $n.BalloonTipText = $env:RA_TEXT; $n.Visible = $true; "
          "$n.ShowBalloonTip(15000); Start-Sleep -Seconds 15; $n.Dispose()")
    env = {**os.environ, "RA_TITLE": title, "RA_TEXT": text[:250]}
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps], env=env)


def save_and_notify(alert: dict) -> None:
    ALERTS.write_text(json.dumps(alert, ensure_ascii=False, indent=1), encoding="utf-8")
    laws = ", ".join(sorted({v["법령명"] for v in alert["새 버전"]}))
    log(f"개정 감지: {laws} (기준일 {alert['기준일']}) → 지난 답변 {alert['점검한 답변']}건 중 "
        f"다시 봐야 할 답 높음 {alert['높음']}건, 중간 {alert['중간']}건")
    for f in alert["목록"]:
        if f["위험도"] == "높음":
            log(f"  [높음] {f['question']} — {f['사유'][:100]}")
    if alert["높음"]:
        notify("규정 개정 감지 — 다시 봐야 할 답 %d건" % alert["높음"],
               f"{laws} 개정 ({alert['기준일'][:4]}.{alert['기준일'][4:6]}.{alert['기준일'][6:]} 시행)\n"
               + "\n".join("· " + f["question"] for f in alert["목록"] if f["위험도"] == "높음")[:200]
               + "\n웹 화면(5_웹화면.bat)에서 확인하세요.")


def main() -> None:
    if "--demo" in sys.argv:
        old = "20230801"
        news = [v for v in known_versions().values() if v["시행일자"] > old]
        bank = [json.loads(l) for l in open(ROOT / "data" / "impact" / "bank_answers.jsonl", encoding="utf-8")]
        log(f"[데모] {old} 기준 답변 {len(bank)}건에 그 뒤 개정 {len(news)}개 버전을 적용")
        alert = check(bank, news)
        alert["데모"] = f"{old[:4]}.{old[4:6]}.{old[6:]} 기준 답변 묶음에 이후 개정을 적용한 시연"
        save_and_notify(alert)
        return
    before = known_versions()
    try:
        run("collect_laws.py")
    except subprocess.CalledProcessError:
        log("법제처 API 조회 실패 — 다음 실행 때 다시 시도")
        return
    new = [v for m, v in known_versions().items() if m not in before]
    if not new:
        log("새 개정 없음")
        return
    run("build_articles.py")
    answers = past_answers()
    if not answers:
        log(f"개정 {len(new)}건 반영 완료 (점검할 지난 답변 없음)")
        return
    save_and_notify(check(answers, new))


if __name__ == "__main__":
    main()
