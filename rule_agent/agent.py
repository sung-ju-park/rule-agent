"""규정 에이전트: 계획 → 검색 → 답변 작성 → 검증(실패 시 재작성) → 정리 (LangGraph)."""
import ast
import json
import operator
import re
from datetime import date
from typing import TypedDict

from langgraph.graph import END, StateGraph

from . import config, prompts
from .llm import LLMError, QuotaExceeded, chat_json
from .search import RuleIndex

MAX_ATTEMPTS = 3
EVID_CHARS = {"조문": 2500, "별표": 6000}
_index = None


def index() -> RuleIndex:
    global _index
    if _index is None:
        _index = RuleIndex()
    return _index


class State(TypedDict, total=False):
    question: str
    mode: str
    as_of: str
    compare: bool
    queries: list
    evidence: list
    draft: dict
    rule_problems: list
    llm_problems: list
    attempts: int
    log: list
    drafts: list
    verify_error: str
    forced_as_of: str
    skip_verify: bool
    strict_quota: bool
    result: dict


# ---------- 노드 ----------
def plan(s: State) -> State:
    q = s["question"]
    try:
        p = chat_json(prompts.PLAN, q)
    except QuotaExceeded:
        if s.get("strict_quota"):
            raise
        p = {}
    except (LLMError, json.JSONDecodeError):
        p = {}
    as_of = p.get("as_of")
    if not (isinstance(as_of, str) and re.fullmatch(r"\d{8}", as_of)):
        as_of = date.today().strftime("%Y%m%d")
    if s.get("forced_as_of"):  # 개정 영향 재생 등에서 기준일을 고정할 때
        as_of = s["forced_as_of"]
    queries = [x for x in (p.get("queries") or []) if isinstance(x, str) and x.strip()][:3] or [q]
    mode = p.get("mode") if p.get("mode") in ("qa", "judge") else "qa"
    return {"mode": mode, "as_of": as_of, "compare": bool(p.get("compare")), "queries": queries,
            "attempts": 0, "log": [f"계획: mode={mode}, 기준일={as_of}, 비교={bool(p.get('compare'))}, 검색어={queries}"]}


def retrieve(s: State) -> State:
    ix = index()
    seen, ev = set(), []
    for q in [s["question"]] + s["queries"]:
        for r in ix.search(q, as_of=s["as_of"], k=4):
            if r["id"] not in seen:
                seen.add(r["id"])
                ev.append({**r, "구분": "기준일 버전"})
    ev.sort(key=lambda r: -r["score"])
    ev = ev[:6]
    seen = {r["id"] for r in ev}  # 잘려 나간 검색 결과도 아래 별표 확장에서 다시 들어올 수 있게
    for r in list(ev):  # 조문·별표가 가리키는 별표(금액표, 지급 구분표 등)를 함께 가져온다
        for a in ix.referenced_annexes(r)[:2]:
            if a["id"] not in seen:
                seen.add(a["id"])
                ev.append({**a, "구분": f"{r.get('조문') or r.get('별표')}이(가) 가리키는 별표", "score": 0})
    ev = ev[:10]
    if s.get("compare"):  # 상위 조문의 바로 이전 버전도 함께 제시
        for r in list(ev[:8]):
            item = r.get("조문") or r.get("별표")
            hist = [h for h in ix.changes(r["법령명"], item) if h["시행일자"] <= s["as_of"]]
            if len(hist) >= 2:
                prev = ix.by_id.get(hist[-2]["id"])
                if prev and prev["id"] not in seen:
                    seen.add(prev["id"])
                    ev.append({**prev, "구분": f"이전 버전({hist[-1]['시행일자']} 시행 개정 전)", "score": 0})
    for i, r in enumerate(ev, 1):
        r["E"] = f"E{i}"
    return {"evidence": ev, "log": s["log"] + [f"검색: 근거 {len(ev)}건 " + ", ".join(_label(r) for r in ev)]}


def draft(s: State) -> State:
    fb = ""
    probs = (s.get("rule_problems") or []) + (s.get("llm_problems") or [])
    if probs:
        fb = "\n\n[이전 답변에서 검수자가 지적한 문제 — 반드시 고칠 것]\n- " + "\n- ".join(probs)
    user = f"[모드] {s['mode']}\n[기준일] {s['as_of']}\n[질문]\n{s['question']}\n\n[근거]\n{_evidence_text(s['evidence'], s['question'] + ' ' + ' '.join(s.get('queries') or []))}{fb}"
    try:
        d = chat_json(prompts.ANSWER, user)
    except QuotaExceeded:
        if s.get("strict_quota"):  # 평가 중에는 한도 소진을 오답으로 저장하지 않고 멈춘다
            raise
        d = {"answer": "(오늘 AI 사용 한도를 다 써서 답을 만들지 못했어요. 한도가 초기화된 뒤 다시 물어봐 주세요.)",
             "verdict": "확인 필요", "citations": []}
    except (LLMError, json.JSONDecodeError) as e:
        d = {"answer": f"(답변 생성 실패: {e})", "verdict": "확인 필요", "citations": []}
    mode = s["mode"]
    if mode == "judge" and d.get("verdict") == "해당없음":  # 분류는 신청이었지만 답변 단계에서 일반 질문으로 판단한 경우
        mode = "qa"
    return {"draft": d, "mode": mode, "drafts": (s.get("drafts") or []) + [d], "attempts": s.get("attempts", 0) + 1,
            "log": s["log"] + [f"답변 작성 {s.get('attempts', 0) + 1}회차: verdict={d.get('verdict')}, 근거={d.get('citations')}"]}


def verify(s: State) -> State:
    d, ev = s["draft"], s["evidence"]
    if s.get("skip_verify"):
        return {"rule_problems": [], "llm_problems": [], "verify_error": "검수 생략",
                "log": s["log"] + ["검증 생략(skip_verify)"]}
    rule = rule_check(s["question"], d, ev, s["mode"])
    llm = []
    if not rule:  # 규칙 검사를 통과한 답만 LLM 검수 (호출 수 절약)
        cited = [r for r in ev if r["E"] in set(d.get("citations") or [])]
        try:
            v = chat_json(prompts.VERIFY, f"[모드] {s['mode']}\n[질문]\n{s['question']}\n\n[근거]\n{_evidence_text(cited, s['question'])}\n\n[답변]\n"
                          + json.dumps(d, ensure_ascii=False),
                          model=config.get("GEMINI_VERIFY_MODEL") or None)
            if not v.get("ok", False):
                llm = [str(p) for p in v.get("problems") or ["검수자가 근거 부족으로 판단"]]
        except QuotaExceeded:
            if s.get("strict_quota"):
                raise
            return {"rule_problems": rule, "llm_problems": [], "verify_error": "검수 모델 오늘 한도 소진",
                    "log": s["log"] + [f"검증 {s['attempts']}회차: 검수 모델 한도 소진 → 담당자 확인으로 넘김"]}
        except (LLMError, json.JSONDecodeError) as e:  # 검수 자체가 안 되면 재작성하지 않고 담당자에게 넘긴다
            return {"rule_problems": rule, "llm_problems": [], "verify_error": f"검수 호출 실패: {str(e)[:120]}",
                    "log": s["log"] + [f"검증 {s['attempts']}회차: 검수 호출 실패 → 담당자 확인으로 넘김"]}
    return {"rule_problems": rule, "llm_problems": llm,
            "log": s["log"] + [f"검증 {s['attempts']}회차: 규칙 문제 {len(rule)}건, 검수 문제 {len(llm)}건"
                               + (" → " + " / ".join(rule + llm) if rule or llm else " → 통과")]}


def route(s: State) -> str:
    if s.get("verify_error"):
        return "finalize"
    if not s["rule_problems"] and not s["llm_problems"]:
        return "finalize"
    return "draft" if s["attempts"] < MAX_ATTEMPTS else "finalize"


def finalize(s: State) -> State:
    d, ev = s["draft"], {r["E"]: r for r in s["evidence"]}
    passed = not s["rule_problems"] and not s["llm_problems"] and not s.get("verify_error")
    cites = []
    for e in d.get("citations") or []:
        r = ev.get(e)
        if r:
            cites.append({"근거": e, "법령명": r["법령명"], "항목": r.get("조문") or r.get("별표"),
                          "제목": r.get("조문제목") or r.get("별표제목"), "시행일자": r["시행일자"],
                          "개정표시": r.get("개정표시", ""), "구분": r["구분"], "id": r["id"]})
    verdict = d.get("verdict", "해당없음")
    if s["mode"] == "judge" and (s["rule_problems"] or s["llm_problems"]):
        verdict = "확인 필요"  # 검증에서 문제가 남았을 때만 판정 보류 (검수 호출 실패는 판정 유지 + 담당자 확인)
    return {"result": {"question": s["question"], "mode": s["mode"], "as_of": s["as_of"],
                       "answer": d.get("answer", ""), "verdict": verdict, "citations": cites,
                       "calculation": d.get("calculation") or [], "missing_info": d.get("missing_info") or [],
                       "verified": passed, "attempts": s["attempts"],
                       "needs_human": not passed or verdict == "확인 필요",
                       "unresolved_problems": s["rule_problems"] + s["llm_problems"]
                       + ([s["verify_error"]] if s.get("verify_error") else []), "log": s["log"],
                       "first_draft": _draft_summary(s["drafts"][0], ev), "evidence_ids": [r["id"] for r in s["evidence"]],
                       "checks": _checks(s, d, cites)}}


def _checks(s: State, d: dict, cites: list) -> list:
    """화면에 보여 줄 검증 체크리스트 (마지막 답안 기준). status: 통과 / 문제 / 미실시"""
    rp = s.get("rule_problems") or []
    has = lambda key: [p for p in rp if key in p]
    out = [{"name": "근거 인용", "status": "통과" if cites and not has("근거") else "문제",
            "detail": f"조문·별표 {len(cites)}건 인용" if cites else "인용한 근거 없음"},
           {"name": "숫자 대조", "status": "문제" if has("답변 숫자") else "통과",
            "detail": has("답변 숫자")[0] if has("답변 숫자") else "답에 쓴 숫자가 모두 인용 근거·질문·계산 결과에 있음"}]
    if d.get("calculation"):
        out.append({"name": "계산 검산", "status": "문제" if has("계산식") else "통과",
                    "detail": has("계산식")[0] if has("계산식") else f"계산식 {len(d['calculation'])}개를 코드로 다시 계산"})
    if s["mode"] == "judge":
        out.append({"name": "판정 형식", "status": "문제" if has("판정 값") else "통과",
                    "detail": f"판정: {d.get('verdict')}"})
    ve = s.get("verify_error")
    if rp and not ve:  # 규칙 검사에서 걸리면 검수 모델은 부르지 않는다
        ve = "규칙 검사에서 문제가 남아 검수하지 않음"
    out.append({"name": "검수 모델", "status": "미실시" if ve else ("문제" if s.get("llm_problems") else "통과"),
                "detail": ve or ("; ".join(s["llm_problems"])[:200] if s.get("llm_problems") else "다른 모델이 근거와 대조해 통과")})
    return out


def _draft_summary(d: dict, ev: dict) -> dict:
    return {"answer": d.get("answer", ""), "verdict": d.get("verdict"),
            "cited": [f"{ev[e]['법령명']}|{ev[e].get('조문') or ev[e].get('별표')}" for e in d.get("citations") or [] if e in ev]}


# ---------- 규칙 기반 검사 ----------
_REF = re.compile(r"제\s*\d+\s*(조(의\s*\d+)?|항|호|장|절)|별표\s*\d+(의\s*\d+)?|\d{4}\s*[.년]\s*\d{1,2}\s*[.월]\s*\d{1,2}\s*[.일]?|E\d+")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _safe_eval(expr: str) -> float:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        raise ValueError(expr)
    return ev(ast.parse(expr.replace(",", "").replace("×", "*").replace("x", "*"), mode="eval"))


_FRAC = re.compile(r"(\d+)\s*분의\s*(\d+)")


def _fmt(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(round(v, 2))


def _nums(text: str) -> set[str]:
    nums = {n.replace(",", "").rstrip(".") for n in _NUM.findall(_REF.sub(" ", text))}
    for a, b in _FRAC.findall(text):  # "10분의 3" → 30(%), 0.3 도 근거 숫자로 인정
        if int(a):
            f = int(b) / int(a)
            nums |= {_fmt(f * 100), _fmt(f), _fmt(1 + f)}
    return nums


def _man(text: str) -> str:
    """'8만 원', '1만원' → 80000, 10000 (근거 표기와 맞추기 위해)"""
    return re.sub(r"(\d+)\s*만\s*(?=원)", lambda m: str(int(m.group(1)) * 10000), text)


def rule_check(question: str, d: dict, ev: list, mode: str) -> list[str]:
    probs = []
    by_e = {r["E"]: r for r in ev}
    cited = [c for c in d.get("citations") or [] if c in by_e]
    bad = [c for c in d.get("citations") or [] if c not in by_e]
    if bad:
        probs.append(f"없는 근거 번호를 인용함: {bad}")
    if not cited and "확인되지 않" not in d.get("answer", ""):
        probs.append("근거를 하나도 인용하지 않음")
    allowed = _nums(_man(question)) | set().union(*[_nums(_man(by_e[c]["본문"])) for c in cited]) if cited else _nums(_man(question))
    calc_results = set()
    for c in d.get("calculation") or []:  # 앞 계산 결과는 다음 계산식에 쓸 수 있다 (80000*0.3 → 80000+24000)
        expr = str(c.get("식", ""))
        if "=" in expr:  # "80000*2 = 160000" 꼴이면 왼쪽만 검산
            expr = expr.split("=")[0]
        parts = [p.strip() for p in re.findall(r"[\d,.\s()+\-*/×]+", expr) if re.search(r"\d", p)]
        expr = max(parts, key=len) if parts else expr  # "광역시 상한액: 80000" → "80000"
        unk = _nums(expr) - allowed - calc_results
        if unk:
            probs.append(f"계산식에 근거·질문·앞 계산 결과에 없는 숫자 사용: {sorted(unk)} (식: {expr})")
        try:
            val = _safe_eval(expr)
            calc_results |= {_fmt(round(val, k)) for k in range(5)} | {str(int(val))}
        except Exception:
            pass  # 글자가 섞여 검산할 수 없는 식은 숫자 출처만 확인한다
    said = d.get("answer", "") + " " + " ".join(str(c.get("설명", "")) for c in d.get("calculation") or [])
    unknown = sorted(n for n in _nums(_man(said)) - allowed - calc_results if len(n) >= 2)
    if unknown:
        probs.append(f"답변 숫자가 인용한 근거·질문·계산 결과에 없음: {unknown}")
    if mode == "judge" and d.get("verdict") not in ("가능", "일부 가능", "확인 필요", "불가"):
        probs.append(f"판정 값이 올바르지 않음: {d.get('verdict')}")
    return probs


# ---------- 보조 ----------
def _label(r: dict) -> str:
    return f"{r['E'] if 'E' in r else ''}{r['법령명'][:6]} {r.get('조문') or r.get('별표')}({r['시행일자']})"


_PARA = re.compile(r"\n(?=[\u2460-\u2473]|<\d+>)")  # ①~⑳, <21>… 항 단위


def _fit(body: str, query: str, limit: int) -> str:
    """긴 조문은 앞부분만 자르지 않고, 질문과 관련 있는 항을 골라 원래 순서대로 담는다.
    (제20조 특별휴가처럼 20개 항이 넘는 조문에서 뒤쪽 항이 잘려 '규정에 없다'고 답하던 문제 수정)"""
    if len(body) <= limit:
        return body
    paras = _PARA.split(body)
    if len(paras) == 1:
        return body[:limit]
    from .search import expand, tokens
    q = set(tokens(expand(query)))
    scored = sorted(range(1, len(paras)), key=lambda i: -len(q & set(tokens(paras[i]))) / (1 + len(paras[i]) / 400))
    keep, used = {0}, len(paras[0])
    for i in scored:
        if used + len(paras[i]) > limit:
            continue
        keep.add(i)
        used += len(paras[i])
    out, prev = [], -1
    for i in sorted(keep):
        if i != prev + 1:
            out.append("(…중략…)")
        out.append(paras[i])
        prev = i
    if prev != len(paras) - 1:
        out.append("(…중략…)")
    return "\n".join(out)


def _evidence_text(ev: list, query: str = "") -> str:
    out = []
    for r in ev:
        kind = "조문" if "조문" in r else "별표"
        body = _fit(r["본문"], query, EVID_CHARS[kind])
        head = f"[{r['E']}] {r['법령명']} {r.get('조문') or r.get('별표')}({r.get('조문제목') or r.get('별표제목')}) " \
               f"| {r['시행일자']} 시행본 | {r['구분']}" + (f" | {r['개정표시']}" if r.get("개정표시") else "")
        out.append(head + "\n" + body)
    return "\n\n".join(out)


def build():
    g = StateGraph(State)
    for name, fn in [("plan", plan), ("retrieve", retrieve), ("draft", draft), ("verify", verify), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.set_entry_point("plan")
    g.add_edge("plan", "retrieve")
    g.add_edge("retrieve", "draft")
    g.add_edge("draft", "verify")
    g.add_conditional_edges("verify", route, {"draft": "draft", "finalize": "finalize"})
    g.add_edge("finalize", END)
    return g.compile()


def ask(question: str, as_of: str | None = None, skip_verify: bool = False, strict_quota: bool = False) -> dict:
    from collections import Counter
    from . import llm
    llm.CALLS.clear()
    init = {"question": question, "skip_verify": skip_verify, "strict_quota": strict_quota}
    if as_of:
        init["forced_as_of"] = as_of
    r = build().invoke(init)["result"]
    r["models_used"] = dict(Counter(llm.CALLS))
    return r
