"""그래프 질의 실행: 라우터 계획 → 템플릿 실행 → 관계 표 + 파생 값 + 근거 조각 → (선택) 공시 글 검색과 RRF (결정 0011 결정 4).

흐름
    질문 ─ route() ─▶ Plan(단계들) ─ execute() ─▶ 경로들 ─ relation_rows() ─▶ 관계 표(사실) + derive() ─▶ 파생 값
                                                        └─ T8 evidence_chunks ─▶ 근거 조각(Hit) ──┐
    질문 ─ (Phase 3 하이브리드 검색) ─────────────────────────────────────────▶ 조각(Hit) ─────────┴─ RRF ─▶ k개

- 사실 층: 관계 표의 행은 그래프에 있는 그대로 (값·유효 기간·근거 접수번호). 여기서 바꾸지 않는다.
- 파생 층: 간접 지분율(경로 지분율의 곱), "자회사를 거쳐서만", 연속 보고서의 재직 기간 합치기. 저장하지 않고 여기서 계산하며
  행마다 rule(어떤 규칙으로 계산했나)을 붙인다 (0011 결정 3).
- 재무 숫자(T9 financials, 0015): Neo4j가 아니라 DuckDB 뷰 financial_ratio를 읽는 단계. 공시 숫자(자산총계·자본총계·순이익)는
  관계 표의 행(rel FINANCIAL)으로, 비율(ROE·ROA·자기자본비율·증가율)은 파생 값으로 낸다 — 다른 템플릿과 같은 사실/파생 나눔.
- 실행 기록(trace): 템플릿 이름·채운 빈칸·경로 수. 답이 틀렸을 때 라우터·템플릿·데이터 중 어디 잘못인지 보려고.

검색기 이름 (eval.run·src.rag.ask의 --retriever):
    graph:only              그래프 근거 조각만 (라우터가 못 고르면 빈 결과)
    graph:hybrid:<모델>      그래프 근거 조각 + neo4j:hybrid:<모델> → RRF. 라우터가 못 고르면 neo4j:hybrid 그대로

CLI (노트북, Neo4j에 조각·관계가 들어가 있어야 함):
    python -m src.graph.query "2025년 12월 31일 기준 우리은행의 최대주주의 최대주주는 누구인가?"
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from src.rag.retrievers.base import BaseRetriever, Retrieval
from src.rag.retrievers.hit import Hit
from src.rag.retrievers.neo4j import rrf_fuse
from src.graph import templates as T
from src.graph.router import Plan, route
from src.loaders.financial_ratio import AMOUNT_COLUMNS, DISCLAIMER, FS_DIV_LABELS, LABELS, NO_DATA_NOTE, RATIO_COLUMNS, RULES, default_fs_div, ratio_rows

MAX_RELATION_ROWS = 50   # LLM에 넘기는 관계 행 상한 (phase4-research 3절 5번 예산)
MAX_DERIVED_ROWS = 80    # LLM에 넘기는 파생 값 줄 상한. 계산(derive)은 전체로 하고 표에만 자른다 (50 → 80: g05 간접만 45곳 + 직접 15곳이 넘침, 2026-11-26)
EVIDENCE_LIMIT = 20
EVIDENCE_PER_DOC = 3   # 보고서 하나에서 가져올 조각 수. 검색 평가가 상위 5개를 보므로 보고서 2곳 이상이 그 안에 들도록


@dataclass
class StepResult:
    template: str
    params: dict
    paths: list[dict]
    note: str | None = None
    scope: list[dict] | None = None   # shared_positions가 0행일 때: 대조한 회사별 임원 수 (position_scope). "없음"의 근거
    table: list[dict] | None = None   # DuckDB 단계(financials)의 결과 행 (financial_ratio). Neo4j 경로(paths)는 비어 있다


@dataclass
class GraphContext:
    question: str
    plan: Plan
    steps: list[StepResult]
    relations: list[dict] = field(default_factory=list)
    derived: list[dict] = field(default_factory=list)
    evidence: list[Hit] = field(default_factory=list)
    truncated: int = 0

    def trace(self) -> dict:
        return {"rule": self.plan.rule, "as_of": self.plan.as_of.isoformat(),
                "mentions": [{"corp_code": m.corp_code, "text": m.text, "current": m.current} for m in self.plan.mentions],
                "steps": [{"template": s.template, "params": s.params, "paths": len(s.paths), "note": s.note} for s in self.steps],
                "relations": len(self.relations), "derived": len(self.derived), "evidence": len(self.evidence), "truncated": self.truncated}


def _s(v) -> str | None:
    """Neo4j Date·숫자를 문자열로 (표에 그대로 적기 위해)."""
    if v is None:
        return None
    return v.iso_format() if hasattr(v, "iso_format") else str(v)


# ---------------------------------------------------------------- 앞 단계 결과로 빈칸 채우기

def top_corp_holders(prev: StepResult) -> list[dict]:
    """1단계 위 주주 중 corp_code가 있는 회사, 지분율 큰 순 첫 번째 → {"corp": ...}. 회사 주주가 없으면 빈 목록."""
    best = None
    for p in prev.paths:
        if len(p["nodes"]) < 2:
            continue
        holder, rel = p["nodes"][1], p["rels"][0]
        if holder.get("has_corp_code") and holder.get("label") == "Corp":
            if best is None or (rel.get("pct") or 0) > (best[1].get("pct") or 0):
                best = (holder, rel)
    return [{"corp": best[0]["key"]}] if best else []


FROM_PREV = {"top_corp_holders": top_corp_holders}


# ---------------------------------------------------------------- T9 재무 숫자 (DuckDB)

DUCKDB_STEPS = {"financials"}


def run_financials(con, params: dict) -> StepResult:
    """financial_ratio에서 한 회사의 행을 고른다. 연결/별도: 질문이 정했고 그쪽 자료가 있으면 그것, 아니면 지주 연결·자회사 별도.
    연도: 질문의 연도만(없으면 전체). 표에 없는 연도는 그대로 두고 _financial_facts가 다음 해 보고서의 전기 칸으로 채운다."""
    corp = params["corp"]
    found = con.execute("SELECT role, corp_name FROM target_corp WHERE corp_code = ?", [corp]).fetchone()
    role, name = found if found else (None, corp)
    rows = ratio_rows(con, corp)
    available = [d for d in FS_DIV_LABELS if any(r["fs_div"] == d for r in rows)]
    asked = params.get("fs_div")
    fs_div = asked if asked in available else default_fs_div(role, available)
    note = None
    if not rows:
        note = "재무 숫자 없음"
    elif asked and asked != fs_div:
        note = f"질문의 {FS_DIV_LABELS[asked]} 재무제표가 없어 {FS_DIV_LABELS[fs_div]}로"
    filled = {**params, "fs_div_used": fs_div, "corp_name": name}
    return StepResult("financials", filled, [], note=note, table=[r for r in rows if r["fs_div"] == fs_div])


def _won(v: int) -> str:
    return f"{v:,}원"


def won_label(v: float) -> str:
    """화면용 짧은 금액: 14,821,513,000,000 → '14.82조 원', 120,000,000,000 → '1,200억 원'.
    LLM 맥락(value)은 원 단위 그대로 두고, 화면에 보낼 value_label에만 쓴다 (답의 숫자가 표기 때문에 바뀌지 않게)."""
    a = abs(v)
    if a >= 1e12:
        return f"{v / 1e12:,.2f}조 원"
    if a >= 1e10:
        return f"{v / 1e8:,.0f}억 원"
    if a >= 1e8:
        return f"{v / 1e8:,.1f}억 원"
    if a >= 1e4:
        return f"{v / 1e4:,.0f}만 원"
    return f"{v:,.0f}원"


def _fin_fact(s: StepResult, year: str, label: str, value: int, rcept_no: str, how: str) -> dict:
    corp, name = s.params["corp"], s.params["corp_name"]
    stlm = f"{year}-12-31"
    return {"src": name, "src_key": corp, "rel": "FINANCIAL", "dst": f"{label} ({year} 사업연도)", "dst_key": None, "dst_has_corp_code": False,
            "value": f"{_won(value)} ({how})", "value_label": f"{won_label(value)} ({how})", "src_corp_code": corp, "dst_corp_code": None,
            "valid_from": stlm, "valid_to": stlm, "source_rcept_no": rcept_no, "source_table": "financial_account", "template": s.template,
            "evidence_key": f"financial_account:{s.params.get('fs_div_used')}"}   # 근거 섹션은 연결/별도에 따라 (templates.EVIDENCE_SECTIONS)


def _financial_facts(s: StepResult) -> list[dict]:
    """공시 숫자 → 관계 표 행. 질문 연도가 표에 없고 다음 해 행이 있으면 그 보고서의 전기 칸(공시에 적힌 값)으로."""
    rows = {r["bsns_year"]: r for r in (s.table or [])}
    div = FS_DIV_LABELS.get(s.params.get("fs_div_used") or "", "")
    want = s.params.get("years") or sorted(rows)
    out = []
    for y in want:
        r = rows.get(y)
        if r:
            for k in AMOUNT_COLUMNS:
                if r[k] is not None:
                    out.append(_fin_fact(s, y, LABELS[k], r[k], r["rcept_no"], f"{div}, 당기"))
            continue
        nxt = rows.get(str(int(y) + 1))
        if nxt:
            for k, label in (("assets_prev", "자산총계"), ("equity_prev", "자본총계"), ("net_income_prev", "당기순이익")):
                if nxt[k] is not None:
                    src = "전년 보고서" if nxt["prev_source"] == "prev_report" else f"{int(y) + 1} 사업보고서의 전기 칸"
                    out.append(_fin_fact(s, y, label, nxt[k], nxt["prev_rcept_no"] or nxt["rcept_no"], f"{div}, {src}"))
    return out


def _pct(v: float) -> str:
    return f"{v * 100:.2f}%"


def _derive_financials(s: StepResult) -> list[dict]:
    """비율(파생 값). 값이 없으면 '계산 불가'로 적는다(다른 계정으로 채우지 않음). 판정(건전/위험)은 하지 않는다."""
    name = s.params["corp_name"]
    div = FS_DIV_LABELS.get(s.params.get("fs_div_used") or "", "")
    if not s.table:
        return [{"rule": "재무 표 조회 (financial_ratio)", "subject": name, "value": NO_DATA_NOTE}]
    rows = {r["bsns_year"]: r for r in s.table}
    out = []
    if s.note and s.params.get("fs_div_used"):
        out.append({"rule": "연결/별도 고르기", "subject": name, "value": s.note})
    for y in s.params.get("years") or sorted(rows):
        r = rows.get(y)
        if r is None:
            out.append({"rule": "재무 표 조회 (financial_ratio)", "subject": f"{name} {y}",
                        "value": f"{y} 사업연도 재무제표는 수집된 자료에 없음 (있는 사업연도: {', '.join(sorted(rows))})"})
            continue
        for k in RATIO_COLUMNS:
            rule = RULES[k]
            if k == "roe":
                rule += " — 이 값의 분자: " + ("지배주주 순이익" if r["roe_basis"] == "owners" else "당기순이익")
            if k in ("roe", "roa", "net_income_growth", "asset_growth") and r["prev_source"] == "frmtrm":
                rule += f" (전년 값은 {y} 사업보고서의 전기 칸)"
            value = f"{LABELS[k]} {_pct(r[k])}" if r[k] is not None else f"{LABELS[k]} 계산 불가 (계정 없음 또는 분모 0)"
            out.append({"rule": rule, "subject": f"{name} {y} ({div})", "value": value, "kind": k, "year": y, "number": r[k]})
    out.append({"rule": "판정 없음 (0015 결정 3)", "subject": name, "value": f"{DISCLAIMER} 건전·위험 같은 판정은 하지 않는다"})
    return out


def execute(driver, plan: Plan, database: str = "neo4j", con=None) -> list[StepResult]:
    """con(DuckDB)은 DuckDB 단계(T9 financials)에만 쓴다. 없으면 그 단계는 빈 결과와 note."""
    out: list[StepResult] = []
    for step in plan.steps:
        params = dict(step.params)
        if step.template in DUCKDB_STEPS:
            if con is None:
                out.append(StepResult(step.template, params, [], note="DuckDB 연결 없음", table=[]))
            else:
                out.append(run_financials(con, params))
            continue
        if step.from_prev:
            fills = FROM_PREV[step.from_prev](out[-1]) if out else []
            if not fills:
                out.append(StepResult(step.template, params, [], note="앞 단계에서 이어 갈 회사를 찾지 못함"))
                continue
            params.update(fills[0])
        result = StepResult(step.template, params, T.run(driver, step.template, params, database))
        scope = DERIVERS.get(step.template, (None, None))[0]
        if scope:
            scope_template, scope_keys = scope
            result.scope = T.run(driver, scope_template, {k: params.get(k) for k in scope_keys}, database)
        out.append(result)
    return out


# ---------------------------------------------------------------- 관계 표 (사실)

# 관계 종류(0011 결정 2)의 화면 이름. 모르는 종류는 코드 그대로
REL_LABELS = {"OWNS": "출자", "HOLDS_POSITION": "임원", "FORMERLY": "옛 이름", "FILED": "제출", "FINANCIAL": "재무 숫자"}

def _value(rel: dict, short: bool = False) -> str:
    """관계 한 줄의 값. short=True면 화면용(금액을 조·억으로). LLM 맥락에는 short=False(원 단위 그대로)."""
    t = rel.get("type")
    if t == "OWNS":
        parts = [f"{rel['pct']}%" if rel.get("pct") is not None else "지분율 없음"]
        if rel.get("book_value") is not None:
            parts.append(f"장부가액 {won_label(rel['book_value']) if short else format(rel['book_value'], ',') + '원'}")
        if rel.get("relate"):
            parts.append(rel["relate"])
        return ", ".join(parts)
    if t == "HOLDS_POSITION":
        text = " / ".join(x for x in (rel.get("title"), rel.get("registered")) if x)
        if rel.get("ceo") and "대표이사" not in (rel.get("title") or ""):
            text += " (담당업무: 대표이사)"   # 직위 칸에는 '회장'만 있는 경우. LLM이 대표이사를 알아보게
        return text
    if t == "FORMERLY":
        return " ".join(x for x in (_s(rel.get("on")), rel.get("reason")) if x)
    return ""


def relation_rows(steps: list[StepResult]) -> list[dict]:
    """경로들 → 관계 행 (같은 관계는 한 번만). 방향은 관계의 실제 방향(start → end) 그대로."""
    rows, seen = [], set()
    for s in steps:
        if s.template in DUCKDB_STEPS:
            rows += _financial_facts(s) if s.table else []
            continue
        for p in s.paths:
            nodes, rels = p["nodes"], p["rels"]
            for i, rel in enumerate(rels):
                key = rel.get("row_key") or (rel.get("type"), nodes[i]["key"], nodes[i + 1]["key"])
                if key in seen:
                    continue
                seen.add(key)
                a, b = nodes[i], nodes[i + 1]
                if rel.get("start_key") == b["key"]:
                    a, b = b, a  # 위로 따라간 경로는 노드 순서가 (회사 ← 주주)라서 관계 방향(주주 → 회사)으로 뒤집는다
                rows.append({"src": a["name"], "src_key": a["key"], "rel": rel.get("type"), "dst": b["name"], "dst_key": b["key"],
                             "dst_has_corp_code": b.get("has_corp_code"), "value": _value(rel), "value_label": _value(rel, short=True),
                             # 화면이 회사 페이지로 이어 주려고 쓴다. Person의 key는 person_id(생년월 포함)라 corp_code 칸에는 Corp만 넣는다
                             "src_corp_code": a["key"] if a.get("label") == "Corp" and a.get("has_corp_code") else None,
                             "dst_corp_code": b["key"] if b.get("label") == "Corp" and b.get("has_corp_code") else None,
                             "valid_from": _s(rel.get("valid_from")), "valid_to": _s(rel.get("valid_to")),
                             "source_rcept_no": rel.get("source_rcept_no") or rel.get("evidence_rcept_no"),
                             "source_table": rel.get("source_table") or rel.get("type"), "template": s.template})
    return rows


# ---------------------------------------------------------------- 파생 값 (규칙 계산, 저장하지 않음)
#
# 파생 값 한 줄 = {"rule": 어떤 규칙으로 계산했나, "subject": 누구에 대한 값, "value": 사람이 읽는 문장, ...구조화된 칸}
# 구조화된 칸(names·count·no_code_count)은 문장과 같은 내용을 기계가 읽기 위한 것이다 (eval/graph_draft.compare). 문장을 다시
# 파싱하지 않게 하려는 것이므로, 문장을 고치면 이 칸도 같이 맞춘다.

def _derive_descendants(s: StepResult) -> list[dict]:
    """출자 경로 템플릿의 파생 값: [단계별 회사 수 합계] + [직접 출자 중 장부가액 최대] + 회사별 줄(가까운 단계·이름 순).

    합계 줄을 맨 앞에 두는 이유: 회사별 줄이 1,000개를 넘으면 LLM 표(to_text)는 앞쪽만 넘기므로 합계가 잘리지 않게.
    """
    best = _descendants_by_company(s.paths)
    out = [_descendants_summary(s, best)]
    if (top := _max_direct_book_value(s)) is not None:
        out.append(top)
    return out + [_descendant_row(b) for b in sorted(best.values(), key=lambda b: (b["min_hops"], b["name"]))]


def _descendants_by_company(paths: list[dict]) -> dict[str, dict]:
    """경로 끝 회사마다: 가장 짧은 경로 길이와 그 경유 회사, 간접 지분율(경로 지분율 곱의 최댓값), corp_code 유무."""
    best: dict[str, dict] = {}
    for p in paths:
        end = p["nodes"][-1]
        pct = 1.0
        for r in p["rels"]:
            if r.get("pct") is None:   # 지분율 없는 구간이 있으면 곱을 알 수 없다 (0으로 치면 진짜 0%와 구분되지 않는다)
                pct = None
                break
            pct *= r["pct"] / 100
        via = [n["name"] for n in p["nodes"][1:-1]]
        hops = len(p["rels"])
        cur = best.get(end["key"])
        if cur is None:
            best[end["key"]] = {"name": end["name"], "min_hops": hops, "pct": pct, "via": via, "has_corp_code": end.get("has_corp_code")}
        else:
            if hops < cur["min_hops"]:
                cur["min_hops"], cur["via"] = hops, via
            known = [v for v in (cur["pct"], pct) if v is not None]
            cur["pct"] = max(known) if known else None   # 경로 중 하나라도 계산되면 그 최댓값
    return best


def _descendant_row(b: dict) -> dict:
    kind = "직접" if b["min_hops"] == 1 else f"간접만({b['min_hops']}단계, {' → '.join(b['via'])} 경유)"
    return {"rule": "출자 경로: 직접/간접, 경로 지분율의 곱", "subject": b["name"],
            "value": f"{kind}, " + (f"간접 지분율 {b['pct'] * 100:.2f}%" if b["pct"] is not None else "간접 지분율 알 수 없음(경로에 지분율 없는 출자 있음)") + ("" if b["has_corp_code"] else ", 국내 공시 대상 아님(corp_code 없음)"),
            "names": [b["name"], *b["via"]]}


def _start_name(s: StepResult) -> str | None:
    """출발 회사 이름: 경로 첫 노드의 이름. 경로가 없으면 빈칸의 corp_code 그대로 (LLM이 고유번호를 회사로 읽지 않게 이름을 쓴다)."""
    for p in s.paths:
        if p.get("nodes"):
            return p["nodes"][0].get("name") or s.params.get("corp")
    return s.params.get("corp")


def _descendants_summary(s: StepResult, best: dict[str, dict]) -> dict:
    hop_counts: dict[int, int] = {}
    for b in best.values():
        hop_counts[b["min_hops"]] = hop_counts.get(b["min_hops"], 0) + 1
    no_code = sum(1 for b in best.values() if not b["has_corp_code"])
    return {"rule": "출자 경로: 단계별 회사 수", "subject": _start_name(s),
            "value": ", ".join(f"{h}단계 {n}곳" for h, n in sorted(hop_counts.items())) + f" (합계 {len(best)}곳, corp_code 없음 {no_code}곳)",
            "count": len(best), "no_code_count": no_code}


def _max_direct_book_value(s: StepResult) -> dict | None:
    """직접 출자(1단계) 중 장부가액 최대: "출자한 회사 중 장부가액이 가장 큰 곳" 질문의 답. 표에서 LLM이 최대를 고르다 틀리지 않게 규칙으로 계산."""
    direct = [(p["rels"][0].get("book_value"), p["nodes"][-1]["name"]) for p in s.paths
              if len(p["rels"]) == 1 and p["rels"][0].get("book_value") is not None]
    if not direct:
        return None
    bv, name = max(direct)
    return {"rule": "직접 출자 중 장부가액 최대", "subject": _start_name(s),
            "value": f"{name} {bv:,.0f}원 ({bv / 1_000_000:,.0f}백만원, 직접 출자 {len(direct)}곳 중)",
            "value_label": f"{name} {won_label(bv)} (직접 출자 {len(direct)}곳 중)", "names": [name]}


def _derive_shared(s: StepResult) -> list[dict]:
    """겸직 템플릿의 판정·대조 범위. 0행이면 '없음'인지 '데이터 없음'인지를 규칙으로 가르고(g10), 행이 있으면 대조 범위를 적는다(g11).
    이 구분을 LLM에 맡기지 않는다. 대조 범위(scope)는 execute가 position_scope 템플릿으로 늘 함께 센다."""
    if not s.paths:
        return _derive_no_shared(s)
    return _derive_shared_scope(s)


def _scope_parts(s: StepResult) -> tuple[list[dict], list[dict], int, str]:
    """(임원이 있는 회사, 임원 표가 없어 0명인 회사, 임원 합계, '사외이사'/'임원')"""
    scope = s.scope or []
    have = [r for r in scope if int(r.get("persons") or 0) > 0]
    none = [r for r in scope if int(r.get("persons") or 0) == 0]
    who = "사외이사" if s.params.get("outside_only") else "임원"
    return have, none, sum(int(r["persons"]) for r in have), who


def _per_corp(have: list[dict]) -> str:
    return ", ".join(f"{r['corp_name']} {r['persons']}명" for r in have)


def _missing_note(none: list[dict], who: str, have: list[dict] | None = None) -> str:
    """임원 표가 없는 회사에 대한 단서. 0명인 회사(아무 데이터 없음)와, 지주 겸직 표(0014)로 들어온 자리만 있는 회사(own_persons = 0)를 나눠 적는다."""
    parts = []
    partial = [r for r in (have or []) if r.get("own_persons") is not None and int(r["own_persons"]) == 0]
    if partial:
        parts.append(f" 임원 표가 없어 지주 겸직 표의 자리만 아는 회사: {_per_corp(partial)} — 그 회사의 {who} 전부가 아니라 지주 임원이 겸하는 자리만")
    if none:
        names = ", ".join(r["corp_name"] for r in none)
        parts.append(f" 임원 표가 없는 {len(none)}곳({names})은 셈에서 빠짐 — 사업보고서를 내지 않는 회사(감사보고서만)라 {who} 데이터가 없고,"
                     f" 그 회사 쪽 겸직은 그래프가 알 수 없음")
    return "".join(parts)


def _scope_row(rule: str, value: str, s: StepResult) -> dict:
    return {"rule": rule, "subject": "겸직", "value": value, "names": [r["corp_name"] for r in (s.scope or []) if r.get("corp_name")]}


def _derive_shared_scope(s: StepResult) -> list[dict]:
    """겸직 행이 있을 때의 대조 범위. 몇 곳 중 몇 곳의 임원 몇 명을 봤고, 임원 표가 없어 빠진 회사가 있는지 (g11, 2026-11-27).
    `scope`가 없으면(옛 호출) 아무것도 적지 않는다."""
    if not s.scope:
        return []
    have, none, total, who = _scope_parts(s)
    return [_scope_row("겸직 대조 범위 (임원 표가 있는 회사만 닫힌 세계)",
                       f"기준일 {s.params.get('as_of')} 회사 {len(have) + len(none)}곳 중 임원 표가 있는 {len(have)}곳의 {who} {total}명을 대조"
                       f" (회사별: {_per_corp(have)}).{_missing_note(none, who, have)}", s)]


def _derive_no_shared(s: StepResult) -> list[dict]:
    """겸직 템플릿이 0행일 때의 판정. 대조한 임원이 1명 이상이면 '없음'(닫힌 세계: 그 범위의 임원은 전부 적재되어 있다),
    0명이면 '없음'이라 하지 않고 데이터가 없다고 적는다(이름 연결 실패·미적재일 수 있음). (g10, 2026-11-26)"""
    have, none, total, who = _scope_parts(s)
    if total == 0:
        return [_scope_row("겸직 판정 보류: 대조 범위에 임원 데이터 없음",
                           f"판정 불가 — 기준일 {s.params.get('as_of')}에 대조할 {who} 데이터가 없음(회사 {len(s.params.get('corps') or [])}곳). '없음'이라 답하지 말 것", s)]
    return [_scope_row("겸직 없음 판정: 대조 범위의 임원 전원을 봄(그래프에 전부 적재됨)",
                       f"없음 — 기준일 {s.params.get('as_of')} 회사 {len(have)}곳의 {who} {total}명 중 두 곳 이상에 있는 사람 0명 (회사별: {_per_corp(have)})."
                       f"{_missing_note(none, who, have)}", s)]


def _derive_tenures(s: StepResult) -> list[dict]:
    """같은 사람·회사·직위가 이어지는 보고서 행들을 기간 하나로. 끝이 열린 행이 있으면 '현재'."""
    spans: dict[tuple, dict] = {}
    for p in s.paths:
        person, corp = p["nodes"][0], p["nodes"][1]
        r = p["rels"][0]
        key = (person["key"], corp["key"], r.get("title"))
        sp = spans.setdefault(key, {"person": person["name"], "corp": corp["name"], "title": r.get("title"), "from": None, "to": None, "open": False})
        vf, vt = _s(r.get("valid_from")), _s(r.get("valid_to"))
        if vf and (sp["from"] is None or vf < sp["from"]):
            sp["from"] = vf
        if vt is None:
            sp["open"] = True
        elif sp["to"] is None or vt > sp["to"]:
            sp["to"] = vt
    out = []
    for sp in sorted(spans.values(), key=lambda x: (x["from"] or "", x["corp"])):
        end = "현재" if sp["open"] else sp["to"]
        out.append({"rule": "연속 보고서 합치기(보고서 기준일 단위)", "subject": sp["person"],
                    "value": f"{sp['corp']} {sp['title']} {sp['from']} ~ {end}", "names": [sp["person"], sp["corp"]]})
    return out


def _derive_lineage(s: StepResult) -> list[dict]:
    """경로 위 회사 중 공시에 이름이 둘 이상 나온 회사: 이름 목록 (옛 이름 → 지금 이름)."""
    out = []
    for p in s.paths:
        for n in p["nodes"]:
            if len(n.get("names") or []) > 1:
                out.append({"rule": "공시에 나온 이름 목록", "subject": n["name"], "value": " → ".join(n["names"]), "names": list(n["names"])})
    return out


# 템플릿 → (보조 질의: (템플릿 이름, 넘길 빈칸) 또는 None, 파생 함수). 템플릿을 늘리면 여기 한 줄과 templates.EVIDENCE_SECTIONS·picker.CHOICES를 본다.
# shared_positions의 보조 질의(position_scope)는 대조 범위를 늘 함께 센다: 0행이면 "없음"인지 "데이터가 없음"인지 가리는 근거(g10)이고,
# 행이 있어도 임원 표가 없는 회사가 몇 곳인지 적어야 "N명이 전부"가 아님을 LLM이 안다 (g11, 2026-11-27)
DERIVERS: dict[str, tuple[tuple[str, tuple[str, ...]] | None, Callable[[StepResult], list[dict]]]] = {
    "descendants": (None, _derive_descendants),
    "person_history": (None, _derive_tenures),
    "shared_positions": (("position_scope", ("as_of", "outside_only", "corps")), _derive_shared),
    "corp_lineage": (None, _derive_lineage),
    "financials": (None, _derive_financials),
}


def derive(steps: list[StepResult]) -> list[dict]:
    out: list[dict] = []
    for s in steps:
        deriver = DERIVERS.get(s.template)
        if deriver:
            out += deriver[1](s)
    return out


# ---------------------------------------------------------------- 근거 조각 (T8)

def evidence(driver, relations: list[dict], limit: int = EVIDENCE_LIMIT, database: str = "neo4j") -> list[Hit]:
    """관계 행에 나온 순서대로 근거 접수번호를 모아 그 보고서의 해당 섹션 조각을 찾는다. 순서가 곧 그래프 쪽 순위."""
    rcepts, sections = [], []
    for r in relations:
        if r["source_rcept_no"] and r["source_rcept_no"] not in rcepts:
            rcepts.append(r["source_rcept_no"])
        for sec in T.EVIDENCE_SECTIONS.get(r.get("evidence_key") or r["source_table"], []):
            if sec not in sections:
                sections.append(sec)
    if not rcepts:
        return []
    recs = T.run(driver, "evidence_chunks",
                 {"rcepts": rcepts, "sections": sections or None, "limit": limit, "per_doc": EVIDENCE_PER_DOC}, database)
    order = {r: i for i, r in enumerate(rcepts)}
    recs.sort(key=lambda r: (order.get(r["rcept_no"], len(order)), r.get("seq") or 0))   # Cypher도 같은 순서로 주지만, 가짜 드라이버(테스트)를 위해 한 번 더
    recs = interleave_by_report(recs)
    n = len(recs)
    return [Hit.from_record(r, n - i) for i, r in enumerate(recs)]


def interleave_by_report(recs: list[dict]) -> list[dict]:
    """보고서별로 번갈아 놓는다: A1 B1 C1 A2 B2 C2 … (보고서 순서는 처음 나온 순서, 보고서 안 순서는 그대로).

    왜: 그래프가 주는 값은 "어느 보고서를 봐야 하는가"다. 같은 보고서의 조각 3개가 1~3위를 다 차지하면
    RRF에서 두 번째 보고서가 7위쯤으로 밀려 상위 5개에서 빠진다 (2026-11-25 평가 g05·g06: 지주 보고서가 1~3위, 정답인 자회사 보고서가 4~5위).
    조정할 숫자가 없는 방법이라 질문 12개에 맞춘 가중치(과적합)를 피한다.
    """
    by_report: dict[str, list[dict]] = {}
    for r in recs:
        by_report.setdefault(r["rcept_no"], []).append(r)
    out: list[dict] = []
    queues = list(by_report.values())
    while queues:
        queues = [q for q in queues if q]
        for q in queues:
            out.append(q.pop(0))
    return out


FILING_GAP_RULE = "정기보고서 끊김(공시 목록, 0005 규칙 4)"


def step_corp_codes(steps: list[StepResult]) -> list[str]:
    """단계 빈칸(corp·other·corps)과 경로 위 회사 노드(고유번호가 있는 것)의 corp_code. 처음 나온 순서."""
    out: list[str] = []
    def add(code):
        if isinstance(code, str) and code and code not in out:
            out.append(code)
    for s in steps:
        for k in ("corp", "other"):
            add(s.params.get(k))
        for c in s.params.get("corps") or []:
            add(c)
        for p in s.paths:
            for n in p.get("nodes", []):
                if n.get("label") == "Corp" and n.get("has_corp_code"):
                    add(n.get("key"))
    return out


def filing_gap_rows(con, corp_codes: list[str], as_of: date) -> list[dict]:
    """질문에 나온 회사 중 기준일에 정기보고서가 끊겨 있던 곳: 파생 값 한 줄씩 (0005 규칙 4).

    끊긴 구간에 걸친 관계 행은 expected_period로 닫혀 있다. 그래서 그 뒤를 물으면 "현재 임원 0행"이 되는데,
    이것은 "임원이 없다"가 아니라 "공시로 알 수 없다"다. LLM이 둘을 헷갈리지 않게 관계 표 앞에 적는다.
    구간 시작(expected_period)이 기준일 이후면 그 날짜의 표는 온전하므로 적지 않는다.
    """
    if con is None or not corp_codes:
        return []
    marks = ", ".join("?" for _ in corp_codes)
    recs = con.execute(
        f"""SELECT g.corp_code, coalesce(t.corp_name, c.corp_name, g.corp_code), g.last_report_nm, g.expected_period, g.next_period
            FROM filing_gap g LEFT JOIN target_corp t USING (corp_code) LEFT JOIN corp c USING (corp_code)
            WHERE g.corp_code IN ({marks}) AND g.expected_period <= ?
              AND (g.next_period IS NULL OR g.next_period > ?)
            ORDER BY g.corp_code, g.expected_period""",
        [*corp_codes, as_of, as_of],
    ).fetchall()
    out = []
    for _code, name, last_nm, expected, nxt in recs:
        value = (f"{last_nm}이 마지막 정기보고서. {expected.isoformat()} 이후 관계는 공시로 알 수 없음 — "
                 f"유효끝이 {expected.isoformat()}인 행은 관계가 끝난 것이 아님")
        if nxt is not None:
            value += f" ({nxt.isoformat()} 기준 보고서부터 다시 냄)"
        out.append({"rule": FILING_GAP_RULE, "subject": name, "value": value, "names": [name]})
    return out


def build_context(question: str, driver, con, today: date | None = None, lineage: list[dict] | None = None,
                  picker=None, database: str = "neo4j") -> GraphContext | None:
    plan = route(question, con, today, lineage, picker)
    if plan is None:
        return None
    steps = execute(driver, plan, database, con)
    rels = relation_rows(steps)
    # 끊긴 구간 줄을 맨 앞에: 파생 값이 MAX_DERIVED_ROWS로 잘려도 남고, LLM이 관계 표보다 먼저 읽는다
    derived = filing_gap_rows(con, step_corp_codes(steps), plan.as_of) + derive(steps)
    ctx = GraphContext(question, plan, steps, rels[:MAX_RELATION_ROWS], derived, truncated=max(0, len(rels) - MAX_RELATION_ROWS))
    ctx.evidence = evidence(driver, ctx.relations, database=database)
    return ctx


def to_text(ctx: GraphContext) -> str:
    """LLM에 넘길 관계 표. 유효 기간과 근거 접수번호를 사실 바로 옆에 둔다 (phase4-research 2.1·2.3).

    파생 값을 관계 행보다 **앞에** 둔다. LLM에 넘길 때 글자 상한(ask.GRAPH_MAX_CHARS)으로 뒤가 잘리는데, 계층 질문의 답
    (단계별 회사 수, 간접만 판정, 간접 지분율)은 파생 값에 있다. 2026-11-26 채점표에서 g05는 관계 50행이 상한을 다 써서
    파생 값이 통째로 잘렸고 LLM이 "찾지 못함"이라고 답했다.
    """
    lines = [f"[그래프 관계표] 기준일 {ctx.plan.as_of.isoformat()} · 규칙 '{ctx.plan.rule}'"]
    if ctx.derived:
        lines.append("[파생 값 — 규칙으로 계산, 공시에 그대로 적힌 값 아님]")
        lines += [f"{d['subject']}: {d['value']}  (규칙: {d['rule']})" for d in ctx.derived[:MAX_DERIVED_ROWS]]
        if len(ctx.derived) > MAX_DERIVED_ROWS:
            lines.append(f"(파생 값 {len(ctx.derived) - MAX_DERIVED_ROWS}개 더 있음 — 잘림. 합계는 위 '단계별 회사 수' 줄)")
    lines.append(f"[관계 {len(ctx.relations)}행" + (f", {ctx.truncated}개 더 있음 — 잘림" if ctx.truncated else "") + "]")
    lines.append("출발 | 관계 | 도착 | 값 | 유효시작 | 유효끝 | 근거접수번호")
    for r in ctx.relations:
        # 쉼표가 아니라 " | "로 나눈다: 값 칸에 "100.0%, 최대주주"·"1,000원"처럼 쉼표가 들어가 칸이 밀리기 때문
        lines.append(" | ".join(str(x) if x is not None else "" for x in
                              (r["src"], r["rel"], r["dst"], r["value"], r["valid_from"], r["valid_to"] or "(유효)", r["source_rcept_no"])))
    if not ctx.relations:
        # 0행의 뜻은 둘: 파생 값에 "없음" 판정이 있으면 정말 없음, 없으면 그래프가 답하지 못한 것(이름 연결 실패 등)
        lines.append("(관계 0행 — 위 파생 값에 '없음' 판정이 있으면 그것이 답. 없으면 그래프가 답하지 못한 것)")
    return "\n".join(lines)


# ---------------------------------------------------------------- 검색기 (eval·ask와 같은 모양)

class GraphRetriever(BaseRetriever):
    """search(question, k) -> list[Hit]. base(Phase 3 검색기)가 있으면 RRF로 합친다. 마지막 실행의 GraphContext는 self.last,
    retrieve()는 그것을 Retrieval.graph로 돌려준다 (ask는 retrieve만 본다)."""

    def __init__(self, driver, con, base=None, lineage: list[dict] | None = None, fetch: int = 20, picker=None,
                 today: date | None = None, database: str = "neo4j"):
        self.driver, self.con, self.base, self.lineage = driver, con, base, lineage
        self.fetch, self.picker, self.today, self.database = fetch, picker, today, database
        self.name = "graph-" + (base.name if base is not None else "only")
        self.last: GraphContext | None = None
        self.error: str | None = None

    def search(self, question: str, k: int) -> list[Hit]:
        from neo4j.exceptions import Neo4jError

        self.error = None
        try:
            self.last = build_context(question, self.driver, self.con, self.today, self.lineage, self.picker, self.database)
        except Neo4jError as e:
            # 템플릿 질의가 실패해도(예: 관계가 아직 안 들어감, 문법 오류) 답은 RAG로 낸다. 실패는 error로 남겨 응답·로그에서 보이게
            self.last, self.error = None, f"{type(e).__name__}: {getattr(e, 'message', None) or e}"
        graph_hits = self.last.evidence if self.last else []
        if self.base is None:
            return graph_hits[:k]
        rag_hits = self.base.search(question, self.fetch)
        if not graph_hits:
            return rag_hits[:k]
        fused = rrf_fuse([[h.as_record() for h in graph_hits], [h.as_record() for h in rag_hits]])
        return [Hit.from_record(r, sc) for r, sc in fused[:k]]

    def retrieve(self, question: str, k: int) -> Retrieval:
        hits = self.search(question, k)
        # 이웃 조각(ask.expand_neighbors)은 전문검색기(base)의 섹션 사전을 쓴다 — 다시 만들지 않는다
        return Retrieval(hits, graph=self.last, graph_error=self.error, section_words=self.base.section_words if self.base is not None else None)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="그래프 질의 (라우터 → 템플릿 → 관계 표). LLM 호출 없음")
    ap.add_argument("question")
    ap.add_argument("--k", type=int, default=5)
    args = ap.parse_args(argv)

    from src.graph.client import connect, settings, wait_until_ready
    from src.graph.load_relations import load_lineage
    from src.loaders.duckdb_store import connect as duck_connect

    s = settings()
    with connect(s) as driver:
        wait_until_ready(driver)
        with duck_connect(read_only=True) as con:
            ctx = build_context(args.question, driver, con, lineage=load_lineage(), database=s.database)
    if ctx is None:
        print("그래프 템플릿에 맞지 않는 질문입니다 → Phase 3 검색(src.rag.ask)으로 답합니다")
        return 0
    import json
    print(json.dumps(ctx.trace(), ensure_ascii=False, indent=2, default=str))
    print(to_text(ctx))
    print(f"\n근거 조각 {len(ctx.evidence)}개:")
    for h in ctx.evidence[: args.k]:
        print(f"  {h.rcept_no}  {h.path}\n      {h.snippet}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
