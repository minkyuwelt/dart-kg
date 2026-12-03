"""재무 평가 질문(f001~f005, type '재무') 정답 후보를 노트북 DB에서 한 장으로 찍는다 (읽기 전용, 0015).

    PYTHONPATH=. python notebooks/financial_answers.py

왜: f001~f003은 웹에서 fixture(API 응답 파일)로 정답 후보를 적었고, f004·f005는 값이 비어 있다.
노트북 DB의 financial_ratio 뷰 값과 접수번호를 한 번에 보고, 그 접수번호를 DART 뷰어에서 열어
"III. 재무에 관한 사항"의 숫자와 맞춰 본 뒤 정답·근거를 적는다 (정답은 사람이 뷰어에서 확인한 것만).

찍는 것
1. 질문마다: 회사·연도·연결/별도의 비율과 그 계산에 쓴 계정 값(자산·자본·순이익·지배주주 순이익, 전년 값과 출처), 접수번호
2. 질문마다 라우터가 고른 템플릿 (기대: financials). draft라 eval.routing은 이 질문들을 건너뛰기 때문에 여기서 본다
"""

from __future__ import annotations

from eval.questions import DEFAULT_QUESTIONS, load_questions
from eval.routing import expected_templates, plan_templates
from src.graph.load_relations import load_lineage
from src.graph.router import route
from src.loaders.duckdb_store import connect

# 질문 id → (회사 이름(target_corp), 사업연도들, 연결 CFS / 별도 OFS, 보여 줄 비율)
CHECKS = {
    "f001": ("하나금융지주", ["2025"], "CFS", "roe"),
    "f002": ("하나금융지주", ["2025"], "CFS", "assets"),
    "f003": ("하나금융지주", ["2025"], "CFS", "net_income_growth"),
    "f004": ("신한지주", ["2023", "2024", "2025"], "CFS", "roe"),
    "f005": ("우리은행", ["2025"], "OFS", "equity_ratio"),
}
COLS = ("bsns_year, fs_div, rcept_no, stlm_dt, assets, equity, net_income, net_income_owners, "
        "assets_prev, equity_prev, net_income_prev, prev_source, prev_rcept_no, roe_basis, roe, roa, equity_ratio, net_income_growth")


def won(v) -> str:
    """원 단위 정수를 '674,590,676,000,000원 (674.6조)'처럼."""
    if v is None:
        return "없음"
    return f"{v:,.0f}원 ({v / 1e12:,.2f}조)"


def pct(v) -> str:
    return "없음(NULL)" if v is None else f"{v * 100:.2f}%"


def corp_code_of(con, name: str) -> str | None:
    rows = con.execute("SELECT corp_code FROM target_corp WHERE corp_name = ?", [name]).fetchall()
    if len(rows) != 1:
        print(f"  !! target_corp에서 '{name}'이 {len(rows)}건 — 이름을 확인하세요")
        return None
    return rows[0][0]


def main() -> None:
    questions = {q.id: q for q in load_questions(DEFAULT_QUESTIONS)}
    with connect(read_only=True) as con:
        lineage = load_lineage()
        for qid, (name, years, fs_div, focus) in CHECKS.items():
            q = questions[qid]
            print(f"\n=== {qid} [{q.status}] {q.question}")
            plan = route(q.question, con, lineage=lineage)
            got, want = plan_templates(plan), expected_templates(q)
            print(f"  라우팅: {got or '-'} (기대 {want}) → {'맞음' if got == want else '다름'}"
                  + (f", 기준일 {plan.as_of}" if plan else ""))
            code = corp_code_of(con, name)
            if code is None:
                continue
            print(f"  회사: {name} {code}, {fs_div}, 볼 값: {focus}")
            recs = con.execute(f"SELECT {COLS} FROM financial_ratio WHERE corp_code = ? AND fs_div = ? AND bsns_year IN ({', '.join('?' for _ in years)}) "
                               "ORDER BY bsns_year", [code, fs_div, *years]).fetchall()
            names = [c.strip() for c in COLS.split(",")]
            if not recs:
                print("  !! financial_ratio에 행이 없음 (백필에 이 회사·연도가 들어왔는지 확인)")
            for rec in recs:
                r = dict(zip(names, rec))
                print(f"  - {r['bsns_year']} 접수번호 {r['rcept_no']} (기준일 {r['stlm_dt']})")
                print(f"      자산총계 {won(r['assets'])} / 전년 {won(r['assets_prev'])}")
                print(f"      자본총계 {won(r['equity'])} / 전년 {won(r['equity_prev'])}")
                print(f"      당기순이익 {won(r['net_income'])} / 전년 {won(r['net_income_prev'])}")
                print(f"      지배주주 순이익 {won(r['net_income_owners'])}")
                print(f"      전년 값 출처: {r['prev_source']}" + (f" ({r['prev_rcept_no']})" if r['prev_rcept_no'] else " (올해 보고서의 전기 칸)"))
                print(f"      ROE {pct(r['roe'])} (분자 {r['roe_basis']}) · ROA {pct(r['roa'])} · 자기자본비율 {pct(r['equity_ratio'])} · 순이익 증가율 {pct(r['net_income_growth'])}")
            print(f"  현재 정답 칸: {q.answer or '(비어 있음)'}")


if __name__ == "__main__":
    main()
