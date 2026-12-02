"""법제처 Open API로 규정 본문을 버전(시행일)별로 내려받는다.

- 표준 라이브러리만 사용 (pip 설치 필요 없음)
- 인증키(OC)는 프로젝트 폴더의 .env 파일 LAW_OC 값에서 읽는다
- 결과: data/raw/<규정명>/<시행일>_<MST>.json, data/raw/index.json
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
BASE = "https://www.law.go.kr/DRF"

# 수집 대상 규정 (정확한 법령명)
LAWS = ["공무원 여비 규정", "국가공무원 복무규정"]

# 이 날짜 이후 시행된 버전만 받는다 (신구 비교용으로 충분한 범위)
SINCE = "20150101"


def load_oc() -> str:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("LAW_OC="):
                return line.split("=", 1)[1].strip()
    oc = os.environ.get("LAW_OC")
    if not oc:
        sys.exit(".env 파일에 LAW_OC=인증키 를 넣어 주세요.")
    return oc


def get_json(path: str, params: dict) -> dict:
    url = f"{BASE}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "rule-agent/0.1"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                text = r.read().decode("utf-8")
            if not text.lstrip().startswith("{"):
                raise RuntimeError("JSON이 아닌 응답(권한 미신청 또는 IP 미등록일 수 있음): " + text[:200])
            return json.loads(text)
        except Exception as e:  # 네트워크 오류는 두 번까지 다시 시도
            if attempt == 2:
                raise
            print(f"  다시 시도 ({e})")
            time.sleep(2)


def list_versions(oc: str, name: str) -> list[dict]:
    """시행일 기준 연혁 목록에서 이름이 정확히 같은 버전만 고른다."""
    found = {}
    for nw in ("1", "3", None):  # 1=연혁, 3=현행 (없으면 전체)
        page = 1
        while True:
            params = {"OC": oc, "target": "eflaw", "type": "JSON", "query": name,
                      "display": 100, "page": page}
            if nw:
                params["nw"] = nw
            res = get_json("lawSearch.do", params).get("LawSearch", {})
            items = res.get("law") or []
            if isinstance(items, dict):
                items = [items]
            for it in items:
                if it.get("법령명한글") == name:
                    found[it["법령일련번호"]] = it
            total = int(res.get("totalCnt") or 0)
            if page * 100 >= total or not items:
                break
            page += 1
            time.sleep(0.3)
    versions = [v for v in found.values() if v.get("시행일자", "") >= SINCE]
    return sorted(versions, key=lambda v: (v["시행일자"], v["법령일련번호"]))


def main() -> None:
    oc = load_oc()
    index = []
    for name in LAWS:
        print(f"[{name}] 버전 목록 조회")
        versions = list_versions(oc, name)
        print(f"  {SINCE} 이후 버전 {len(versions)}개")
        folder = RAW / name.replace(" ", "_")
        folder.mkdir(parents=True, exist_ok=True)
        for v in versions:
            mst, efyd = v["법령일련번호"], v["시행일자"]
            out = folder / f"{efyd}_{mst}.json"
            if not out.exists():
                body = get_json("lawService.do", {"OC": oc, "target": "law", "MST": mst, "type": "JSON"})
                out.write_text(json.dumps(body, ensure_ascii=False, indent=1), encoding="utf-8")
                print(f"  저장: {out.name} ({v.get('제개정구분명')}, 현행여부={v.get('현행연혁코드')})")
                time.sleep(0.3)
            index.append({"법령명": name, "MST": mst, "시행일자": efyd,
                          "공포일자": v.get("공포일자"), "공포번호": v.get("공포번호"),
                          "제개정구분": v.get("제개정구분명"), "현행연혁": v.get("현행연혁코드"),
                          "파일": str(out.relative_to(ROOT)).replace("\\", "/")})
    (RAW / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n완료: 총 {len(index)}개 버전 → data/raw/index.json")


if __name__ == "__main__":
    main()
