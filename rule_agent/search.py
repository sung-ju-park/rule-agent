"""조문·별표 검색 (BM25, 외부 패키지 없음).

- 기준일(as_of)을 주면 그날 시행 중이던 버전에서만 찾는다.
- 한국어는 띄어쓰기·조사 때문에 단어 단위가 약해서 글자 2-gram과 단어를 함께 쓴다.
"""
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROC = ROOT / "data" / "processed"


# 일상 표현 → 규정 용어 (검색어에만 덧붙임)
SYNONYMS = {"해외": "국외", "외국": "국외", "출장비": "여비", "휴가": "연가 병가 공가 특별휴가",
            "월차": "연가", "연차": "연가", "아파서": "병가 질병", "결혼": "경조사 결혼",
            "출산": "출산휴가", "아내": "배우자", "남편": "배우자", "같이": "동행", "함께": "동행", "호텔": "숙박비", "밥값": "식비", "교통비": "운임",
            "기차": "철도운임", "ktx": "철도운임", "비행기": "항공운임", "자가용": "자동차운임"}


STOP = {"규정", "공무원", "국가공무원", "얼마", "며칠", "가능", "있어", "있나요", "되나요", "예전", "지금"}


def expand(query: str) -> str:
    extra = [v for k, v in SYNONYMS.items() if k in query.lower()]
    return query + (" " + " ".join(extra) if extra else "")


def tokens(s: str) -> list[str]:
    s = re.sub(r"[ㆍ·‧]", " ", s.lower())
    words = re.findall(r"[가-힣a-z0-9]+", s)
    grams = [w[i:i + 2] for w in words for i in range(len(w) - 1)]
    return words + grams


class RuleIndex:
    def __init__(self):
        rows = [json.loads(l) for l in open(PROC / "articles.jsonl", encoding="utf-8")]
        rows += [json.loads(l) for l in open(PROC / "annexes.jsonl", encoding="utf-8")]
        self.rows = [r for r in rows if not r.get("삭제")]
        self.by_id = {r["id"]: r for r in self.rows}
        self.history = json.loads((PROC / "history.json").read_text(encoding="utf-8"))
        # 법령별 버전 목록 (시행일, MST)
        self.versions = defaultdict(set)
        for r in self.rows:
            self.versions[r["법령명"]].add((r["시행일자"], r["MST"]))
        self.toks = [Counter(tokens(self._doc_text(r))) for r in self.rows]
        self.lens = [sum(t.values()) for t in self.toks]
        self.avg = sum(self.lens) / len(self.lens)
        self.df = Counter(t for tk in self.toks for t in tk)
        self.N = len(self.rows)

    @staticmethod
    def _doc_text(r: dict) -> str:
        head = f"{r['법령명']} {r.get('조문', r.get('별표', ''))} {r.get('조문제목', r.get('별표제목', ''))} {r.get('장', '')}"
        return (head + "\n") * 3 + r["본문"]  # 조문 제목·별표 제목에 가중치

    def version_on(self, law: str, as_of: str) -> tuple[str, str] | None:
        """as_of(YYYYMMDD)에 시행 중이던 버전. 같은 날 시행 버전이 여럿이면 나중 공포분."""
        cands = [v for v in self.versions[law] if v[0] <= as_of]
        return max(cands, key=lambda v: (v[0], int(v[1]))) if cands else None

    def search(self, query: str, as_of: str | None = None, law: str | None = None,
               k: int = 5) -> list[dict]:
        as_of = as_of or date.today().strftime("%Y%m%d")
        allowed = {}
        for name in self.versions:
            if law and name != law:
                continue
            v = self.version_on(name, as_of)
            if v:
                allowed[name] = v[1]
        q = Counter(tokens(expand(query)))
        qwords = {w for w in re.findall(r"[가-힣a-z0-9]{2,}", expand(query).lower())
                  if w not in STOP}
        k1, b = 1.5, 0.75
        scored = []
        for i, r in enumerate(self.rows):
            if allowed.get(r["법령명"]) != r["MST"]:
                continue
            tf, s = self.toks[i], 0.0
            for t, qn in q.items():
                if t not in tf:
                    continue
                idf = math.log(1 + (self.N - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += qn * idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * self.lens[i] / self.avg))
            title = (r.get("조문제목") or r.get("별표제목") or "").lower()
            for w in qwords:  # 질문 단어가 조문·별표 제목에 그대로 들어 있으면 가산점
                if w in title:
                    s += 3 * math.log(1 + self.N / (1 + self.df.get(w, 0)))
            if s > 0:
                scored.append((s, r))
        scored.sort(key=lambda x: -x[0])
        return [{**r, "score": round(s, 2)} for s, r in scored[:k]]

    def referenced_annexes(self, r: dict) -> list[dict]:
        """조문 본문이 가리키는 별표(예: '별표 2에 따라')를 같은 버전에서 찾아 준다."""
        out = []
        for m in re.finditer(r"별표\s*(\d+)(?:의\s*(\d+))?", r["본문"]):
            no = f"별표 {int(m.group(1))}" + (f"의{int(m.group(2))}" if m.group(2) else "")
            a = self.by_id.get(f"{r['법령명']}|{r['시행일자']}|{r['MST']}|{no}")
            if a and a not in out:
                out.append(a)
        return out

    def changes(self, law: str, item: str) -> list[dict]:
        """조문(예: 제18조)이나 별표(예: 별표 2)의 내용이 바뀐 시점들."""
        return self.history.get(f"{law}|{item}", [])
