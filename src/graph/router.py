"""질문 → 그래프 템플릿 계획 (결정 0011 결정 4의 "라우터").

하는 일 두 가지
1) 어느 템플릿인가: 단어 패턴(규칙)으로 고른다. 규칙은 빠르고 공짜이며 결과가 늘 같다.
   재무 숫자 질문("KB금융 ROE 추이")은 T9 financials — Neo4j가 아니라 DuckDB 뷰 financial_ratio를 읽는 단계다 (0015 결정 4). 규칙으로만 고른다.
   규칙으로 못 고르면 picker(선택, src/graph/picker.py — LLM이 "템플릿 1~8 중 몇 번"만 고름)에게 묻고, 그래도 없으면 None → 그래프 없이 RAG만.
   picker를 넣지 않으면 규칙만 쓴다.
2) 빈칸에 무엇을 넣나: 회사 이름 → corp_code는 DuckDB 사전(target_corp·공시에 나온 이름·corp 테이블·corp_lineage.csv)으로,
   날짜는 "2024년 말" → 2024-12-31처럼 규칙으로. 추측하지 않는다 — 회사를 못 찾으면 그래프를 쓰지 않는다.

계획(Plan)은 단계(Step)의 목록이다. 뒤 단계가 앞 단계 결과를 쓰는 경우(최대주주의 대표이사)는 `from_prev`로 적는다.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date

import duckdb

from src.graph.names import CorpMention, bare, find_corps  # 질문 속 회사 찾기는 names.py 한 벌 (A2)
from src.graph.templates import MAX_DEPTH

TITLES = ("대표이사", "사외이사", "회장", "사장", "감사위원", "이사회 의장")


@dataclass
class Step:
    template: str
    params: dict
    from_prev: str | None = None   # 앞 단계 결과에서 빈칸을 채우는 방법 이름 (query.py의 FROM_PREV)


@dataclass
class Plan:
    rule: str                      # 어느 규칙이 골랐나 (실행 기록)
    steps: list[Step]
    as_of: date
    mentions: list[CorpMention] = field(default_factory=list)


# ---------------------------------------------------------------- 날짜

_DATE_PATTERNS = [
    (re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"), lambda y, m, d: date(int(y), int(m), int(d))),
    (re.compile(r"(\d{4})[.-](\d{1,2})[.-](\d{1,2})"), lambda y, m, d: date(int(y), int(m), int(d))),
    (re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*말?"), lambda y, m: date(int(y), int(m), calendar.monthrange(int(y), int(m))[1])),
    (re.compile(r"(\d{4})\s*년\s*(?:말|연말|기말)"), lambda y: date(int(y), 12, 31)),
    # "2024년 사업보고서 기준" = 그 사업연도 말(12-31) 기준. 평가 세트의 시점 질문이 이 표현을 쓴다.
    # 없으면 아래 '날짜 없음 → 오늘'로 떨어져 2024년 질문에 지금 임원을 내놓는다 (2026-11-26 채점표 d004·d028에서 확인)
    (re.compile(r"(\d{4})\s*년\s*사업보고서"), lambda y: date(int(y), 12, 31)),
]


def parse_as_of(question: str, today: date | None = None) -> tuple[date, str]:
    """(기준일, 어떻게 정했나). 날짜가 없거나 '현재·지금'이면 오늘. 'YYYY년'만 있으면 그해 말로 보지 않는다(뜻이 둘이라) → 오늘.
    'YYYY년 사업보고서'는 그 사업연도 말로 본다."""
    for pattern, make in _DATE_PATTERNS:
        m = pattern.search(question)
        if m:
            return make(*m.groups()), "질문의 날짜"
    return today or date.today(), "날짜 없음 → 오늘"


# ---------------------------------------------------------------- 회사 이름

def holdings(con: duckdb.DuckDBPyConnection) -> list[str]:
    return [r[0] for r in con.execute("SELECT corp_code FROM target_corp WHERE role = 'holding' ORDER BY corp_code").fetchall()]


def group_of(con: duckdb.DuckDBPyConnection, holding: str) -> list[str]:
    """지주 + 그 직속 자회사 (target_corp 기준)."""
    rows = con.execute("SELECT corp_code FROM target_corp WHERE corp_code = ? OR parent_corp_code = ? ORDER BY corp_code", [holding, holding]).fetchall()
    return [r[0] for r in rows]


# ---------------------------------------------------------------- 재무 숫자 (T9, 0015)

# 뷰 financial_ratio에 있는 숫자·비율을 묻는 말. "순이익"은 "당기순이익·지배주주 순이익"을 함께 덮는다
FINANCIAL_WORDS = re.compile(r"ROE|ROA|자기자본비율|자산\s*총계|총자산|자본\s*총계|순이익|자산\s*증가|재무\s*(건전성|상태|숫자|추이|비율)")
# 같은 말이 들어가도 표에 없는 것을 묻는 꼴 → 재무 단계로 보내지 않는다(RAG만). 예측치(평가 n002 "2027년 예상 당기순이익"),
# 감독 규제 지표(BIS·K-ICS·NCR·고정이하여신 — 재무제표가 아니라 규제 보고), 부채비율(금융사에는 뜻이 달라 넣지 않음, 0015 결정 3)
FINANCIAL_EXCLUDE = re.compile(r"예상|전망|목표|계획|BIS|K-?ICS|지급여력|순자본비율|NCR|고정이하|NPL|부채\s*비율|LCR")


def financial_params(question: str, corp: str) -> dict | None:
    """재무 숫자 질문이면 T9 빈칸, 아니면 None. 연도는 질문의 'YYYY년'을 모두, 범위(부터·~)면 사이 연도까지(없으면 전체 = 추이),
    연결/별도는 질문에 그 말이 있을 때만 정하고 없으면 None(회사 역할로 기본값: 지주 연결, 자회사 별도)."""
    if not FINANCIAL_WORDS.search(question) or FINANCIAL_EXCLUDE.search(question):
        return None
    years = set(re.findall(r"(20\d\d)\s*년", question))
    # "2023년부터 2025년까지"·"2023~2025년"은 사이 연도까지 (2026-12-03 평가 f004: 2024가 빠져 LLM이 추이를 답하지 못함)
    for a, b in re.findall(r"(20\d\d)\s*년?\s*(?:부터|~|-|–)\s*(20\d\d)\s*년", question):
        years |= {str(y) for y in range(int(a), int(b) + 1)} if int(a) <= int(b) else set()
    years = sorted(years)
    fs_div = "CFS" if "연결" in question else "OFS" if "별도" in question else None
    return {"corp": corp, "years": years or None, "fs_div": fs_div}


# ---------------------------------------------------------------- 규칙

def _title(question: str) -> str | None:
    for t in TITLES:
        if t in question:
            return t
    return None


def _depth(question: str, default: int) -> int:
    m = re.search(r"(\d)\s*단계", question)
    if m:
        return max(1, min(MAX_DEPTH, int(m.group(1))))
    if "증손" in question:
        return 3
    if "손자" in question or "거쳐" in question or "간접" in question:
        return 2
    return default


def route(question: str, con: duckdb.DuckDBPyConnection, today: date | None = None, lineage: list[dict] | None = None,
          picker=None) -> Plan | None:
    """질문 → Plan. 그래프로 답할 질문이 아니거나 회사를 못 찾으면 None (RAG만 쓴다).

    규칙의 순서가 중요하다: 더 구체적인 꼴("최대주주의 최대주주")을 먼저 본다."""
    q = question
    as_of, _ = parse_as_of(q, today)
    mentions = find_corps(con, q, lineage)
    corp = mentions[0].corp_code if mentions else None
    title = _title(q)
    iso = as_of.isoformat()

    def plan(rule: str, *steps: Step) -> Plan:
        return Plan(rule, list(steps), as_of, mentions)

    # 통합: 겸직 (회사가 없어도 "4대 금융지주"면 지주 넷)
    if re.search(r"두\s*곳\s*이상|동시에|겸(직|하|임)|함께\s*맡", q):
        outside = "사외이사" in q
        if re.search(r"4대\s*금융지주|금융지주\s*중|지주\s*중", q) and not corp:
            return plan("겸직: 지주 넷", Step("shared_positions", {"as_of": iso, "outside_only": outside, "corps": holdings(con), "must": None}))
        if corp:
            scope = group_of(con, corp) if re.search(r"자회사|계열", q) else [m.corp_code for m in mentions]
            if len(scope) >= 2:
                return plan("겸직: 회사 묶음", Step("shared_positions", {"as_of": iso, "outside_only": outside, "corps": scope, "must": corp}))
        return None
    if not corp:
        return _pick(picker, q, as_of, mentions)

    # 재무 숫자 (T9): DuckDB 표에 답이 그대로 있고 비율은 규칙으로 계산한다. 다른 꼴보다 먼저 — "KB금융지주 자산총계"에 회사 이름 규칙이 끼지 않게
    fin = financial_params(q, corp)
    if fin:
        return plan("재무 숫자", Step("financials", fin))

    # 추론: 최대주주의 최대주주 / 최대주주가 가진 회사 / 최대주주의 임원
    if re.search(r"최대주주의\s*최대주주", q):
        return plan("최대주주 체인", Step("holder_chain", {"corp": corp, "as_of": iso, "depth": 2}))
    if re.search(r"최대주주(가|이)\s*.*(가진|보유|출자)", q):
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", q)
        return plan("최대주주 → 그 회사의 출자",
                    Step("holder_chain", {"corp": corp, "as_of": iso, "depth": 1}),
                    Step("descendants", {"as_of": iso, "depth": 1, "min_pct": float(pct.group(1)) if pct else None}, from_prev="top_corp_holders"))
    if re.search(r"최대주주의\s*(대표이사|사외이사|임원|회장|사장|이사)", q):
        return plan("최대주주 → 그 회사의 임원",
                    Step("holder_chain", {"corp": corp, "as_of": iso, "depth": 1}),
                    Step("facts_at", {"as_of": iso, "kind": "positions", "title": title}, from_prev="top_corp_holders"))

    # 의미: 이름이 바뀐 회사 (질문의 이름 ≠ 지금 이름, 또는 그런 뜻의 말)
    said, now = bare(mentions[0].text), bare(mentions[0].current)
    renamed = said not in now and now not in said   # 'KB금융' ↔ 'KB금융지주'는 줄임말이지 옛 이름이 아니다
    if re.search(r"지금\s*어떤\s*회사|이어지|이어\s*보|옛\s*이름|이름이\s*바뀐|사명", q) or renamed:
        steps = [Step("corp_lineage", {"corp": corp, "name": mentions[0].text})]
        if "최대주주" in q:
            steps.append(Step("facts_at", {"corp": corp, "as_of": iso, "kind": "holders", "title": None}))
        elif title or "임원" in q:
            steps.append(Step("facts_at", {"corp": corp, "as_of": iso, "kind": "positions", "title": title}))
        return plan("이름 이력", *steps)

    # 계층: 아래로 (자회사·손자회사·간접)
    if re.search(r"손자|아래|거쳐|간접|자회사|출자\s*대상", q):
        # "지분 50% 이상"처럼 지분율 기준이 있으면 경로의 모든 단계에 같은 기준 (템플릿 T2의 min_pct, '이상' = >=)
        cut = re.search(r"(\d+(?:\.\d+)?)\s*%\s*이상", q)
        return plan("출자 아래로", Step("descendants", {"corp": corp, "as_of": iso, "depth": _depth(q, 2),
                                                      "min_pct": float(cut.group(1)) if cut else None}))

    # 계층 1단계: "X가 출자한 회사 중 …" (장부가액 최대 등). T2의 OWNS에 장부가액이 있어 표 조각을 읽는 것보다 정확하다
    # (2026-11-26 채점표 d068·d094: 지주 출자 표 조각이 잘려 LLM이 최대값을 못 찾음). 깊이는 질문에 손자·단계가 없으면 1
    if re.search(r"출자(한|하고\s*있는)?\s*회사|출자\s*중", q):
        return plan("출자한 회사", Step("descendants", {"corp": corp, "as_of": iso, "depth": _depth(q, 1), "min_pct": None}))

    # 통합: 임원 이력
    if re.search(r"거쳤|거쳐\s*왔|이력|경력|어느\s*계열사", q):
        return plan("임원 이력", Step("person_history", {"corp": corp, "as_of": iso, "title": title, "person": None}))

    # 추론: 두 회사 사이 경로
    if len(mentions) >= 2 and re.search(r"경로|어떻게\s*(이어|연결)", q):
        return plan("두 회사 경로", Step("ownership_path", {"corp": corp, "other": mentions[1].corp_code, "as_of": iso}))

    return _pick(picker, q, as_of, mentions)


def plan_for(name: str, question: str, as_of: date, mentions: list[CorpMention], rule: str) -> Plan | None:
    """템플릿 이름이 정해진 뒤 빈칸(회사·날짜·깊이·직위)을 규칙으로 채운다. 못 채우면 None (추측하지 않음).
    LLM 고르기(picker)가 번호를 고른 뒤 쓴다 — 빈칸 채우기 규칙(_depth·_title)은 route의 규칙들과 같은 것 (코드 리뷰 A5, picker.default_plan에서 옮김)."""
    iso = as_of.isoformat()
    corp = mentions[0].corp_code if mentions else None
    params: dict | None
    if name == "shared_positions":
        params = {"as_of": iso, "outside_only": "사외이사" in question, "corps": [m.corp_code for m in mentions], "must": None} if len(mentions) >= 2 else None
    elif name == "ownership_path":
        params = {"corp": corp, "other": mentions[1].corp_code, "as_of": iso} if len(mentions) >= 2 else None
    elif corp is None:
        params = None
    elif name == "holder_chain":
        params = {"corp": corp, "as_of": iso, "depth": 2}
    elif name == "descendants":
        params = {"corp": corp, "as_of": iso, "depth": _depth(question, 1), "min_pct": None}
    elif name == "person_history":
        params = {"corp": corp, "as_of": iso, "title": _title(question), "person": None}
    elif name == "corp_lineage":
        params = {"corp": corp, "name": mentions[0].text}
    elif name == "facts_at":
        params = {"corp": corp, "as_of": iso, "kind": None, "title": _title(question)}
    else:
        params = None
    if params is None:
        return None
    return Plan(rule, [Step(name, params)], as_of, mentions)


def _pick(picker, question: str, as_of: date, mentions: list[CorpMention]) -> Plan | None:
    """규칙으로 못 고른 질문. picker가 있으면 Plan을 받고(고르기만), 없으면 None."""
    if picker is None:
        return None
    return picker(question, as_of, mentions)
