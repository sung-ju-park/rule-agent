"""개정 영향 추적: 규정이 바뀌었을 때 예전에 한 답변 중 무엇을 다시 봐야 하는지 찾는다.

답변 하나(질문·기준일·인용 근거·검색 근거)를 새 기준일과 비교해 위험도를 매긴다.
  높음  — 인용한 조문에서 답에 쓴 숫자가 사라졌거나, 질문과 관련된 내용이 추가·삭제됨
  중간  — 인용한 조문의 문구가 바뀌었지만 답에 쓴 숫자는 그대로임
  낮음  — 인용하지 않은 검색 근거만 바뀜
  없음  — 관련 조문이 바뀌지 않음
LLM 없이 규칙과 검색 점수만으로 계산하므로 수천 건도 바로 훑을 수 있다.
"""
import difflib
import math
import re

from .search import RuleIndex, expand, tokens

RELEVANCE_MIN = 0.35   # 질문의 중요 글자쌍 중 추가·삭제된 문장에 들어 있는 비율(가중) 기준
_NOISE = re.compile(r"<(개정|신설|전문개정|본조신설)[^>]*>|\[(개정|신설|전문개정|본조신설|제목개정)[^\]]*\]|<img[^>]*>|</img>|[─-╿]")
_REF = re.compile(r"(?<![\d.])\d{1,2}\.(?![\d])|제\s*\d+\s*(조(의\s*\d+)?|항|호|장|절)|별표\s*\d+(의\s*\d+)?|\d{4}\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}\.?")


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", _NOISE.sub(" ", t or "")).strip()


def _nums(t: str) -> set[str]:
    t = re.sub(r"(\d+)\s*만\s*(?=원)", lambda m: str(int(m.group(1)) * 10000), t)
    return {n.replace(",", "") for n in re.findall(r"\d[\d,]*", _REF.sub(" ", t)) if len(n.replace(",", "")) >= 1}


def _flat(t: str) -> str:
    t = re.sub(r"(\d+)\s*만\s*(?=원)", lambda m: str(int(m.group(1)) * 10000), _clean(t))
    t = _REF.sub(" ", t)  # 조문 번호·날짜 속 숫자는 비교에서 뺀다
    t = re.sub(r"(?<=\d),(?=\d{3})", "", t)  # 80,000 → 80000
    return re.sub(r"[\s|]+", " ", t)  # 숫자끼리 붙지 않게 공백은 하나로 남긴다


def lost_numbers(answer: str, old: str, new: str) -> list[str]:
    """답에 쓴 숫자가 옛 조문에서 놓여 있던 자리(앞 12글자 + 숫자, 전부)가 새 조문에서 사라졌는지.
    '3년이상4년미만15' → '3년이상4년미만16' 처럼 숫자는 남아 있어도 그 자리의 값이 바뀐 경우를 잡는다."""
    o, n = _flat(old), _flat(new)
    lost = []
    for num in _nums(answer):
        ctxs = [o[max(0, m.start() - 12):m.end()] for m in re.finditer(rf"(?<!\d){num}(?!\d)", o)]
        if ctxs and all(c not in n for c in ctxs):  # 그 숫자가 놓였던 자리가 하나도 남지 않았을 때만
            lost.append(num)
    return sorted(lost)


def text_at(ix: RuleIndex, law: str, item: str, as_of: str) -> str | None:
    v = ix.version_on(law, as_of)
    if not v:
        return None
    r = ix.by_id.get(f"{law}|{v[0]}|{v[1]}|{item}")
    return r["본문"] if r else None


def changed_parts(old: str, new: str) -> tuple[str, str]:
    """(추가된 글, 삭제된 글)"""
    a, b = _clean(old), _clean(new)
    added, removed = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            removed.append(a[i1:i2])
        if op in ("replace", "insert"):
            added.append(b[j1:j2])
    return " ".join(added), " ".join(removed)


def relevance(ix: RuleIndex, question: str, text: str) -> float:
    """질문의 글자쌍(희귀할수록 가중) 중 text에 들어 있는 비율"""
    q = {t for t in tokens(expand(question)) if len(t) == 2}
    if not q or not text:
        return 0.0
    have = set(tokens(text))
    w = {t: math.log(1 + ix.N / (1 + ix.df.get(t, 0))) for t in q}
    return sum(w[t] for t in q if t in have) / sum(w.values())


def assess(ix: RuleIndex, ans: dict, new_as_of: str) -> dict:
    """ans: {question, answer, as_of, citations:[id...], evidence_ids:[id...]}"""
    old_as_of = ans["as_of"]
    cited = {tuple(i.split("|")[0::3]) for i in ans.get("citations", [])}
    items = {tuple(i.split("|")[0::3]) for i in ans.get("evidence_ids", [])} | cited
    # 새 기준일 검색 상위 3건도 본다 — 예전엔 없던 조항이 새로 생긴 경우를 잡기 위해
    for r in ix.search(ans["question"], as_of=new_as_of, k=3):
        items.add((r["법령명"], r.get("조문") or r.get("별표")))
    findings, level = [], "없음"
    rank = {"없음": 0, "낮음": 1, "중간": 2, "높음": 3}
    for law, item in sorted(items):
        old, new = text_at(ix, law, item, old_as_of), text_at(ix, law, item, new_as_of)
        if _clean(old or "") == _clean(new or ""):
            continue
        added, removed = changed_parts(old or "", new or "")
        if not (added or removed).strip():
            continue
        is_cited = (law, item) in cited
        lost = lost_numbers(ans["answer"], old, new or "") if (is_cited and old) else []
        rel = relevance(ix, ans["question"], added + " " + removed)
        if lost or rel >= RELEVANCE_MIN:
            lv = "높음"
        elif is_cited:
            lv = "중간"
        else:
            lv = "낮음"
        why = []
        if old is None:
            why.append("새로 생긴 조항")
        elif new is None:
            why.append("삭제된 조항")
        if lost:
            why.append(f"답에 쓴 숫자 {lost}가 새 조문에 없음")
        if rel >= RELEVANCE_MIN:
            why.append(f"질문과 관련된 문장이 바뀜(관련도 {rel:.2f})")
        if not why:
            why.append("인용 조문 문구 변경" if is_cited else "참고 조문 변경")
        findings.append({"법령명": law, "항목": item, "인용": is_cited, "위험도": lv, "사유": ", ".join(why),
                         "관련도": round(rel, 2), "추가": added[:200], "삭제": removed[:200]})
        if rank[lv] > rank[level]:
            level = lv
    return {"위험도": level, "근거변경": findings}
