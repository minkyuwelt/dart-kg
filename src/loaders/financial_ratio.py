"""재무 표 읽기 — 뷰 financial_ratio(sql/schema.sql)를 회사 페이지·질문이 쓰는 꼴로 (0015 결정 3·4).

계산은 뷰가 한다(저장하지 않는 파생 층). 여기서는 고르고 모양만 바꾼다:
  - 회사 하나의 연도별 행을 연결(CFS)·별도(OFS)로 나눠 돌려준다
  - 처음 보여 줄 쪽(default_fs_div): 지주는 연결, 자회사는 별도. 그쪽 행이 없으면 있는 쪽
  - 모든 행에 근거 보고서(rcept_no)를 둔다. 전년 값을 다른 보고서에서 가져왔으면 그 번호(prev_rcept_no)도

읽기만 한다. API(src/api/main.py)와 그래프 질의(src/graph/query.py의 T9 financials)가 같은 함수를 쓴다.
"""

from __future__ import annotations

import duckdb

FS_DIV_LABELS = {"CFS": "연결", "OFS": "별도"}

# 화면·답에 쓰는 칸 (뷰의 칸 이름 그대로)
AMOUNT_COLUMNS = ("assets", "equity", "net_income", "net_income_owners")
RATIO_COLUMNS = ("roe", "roa", "equity_ratio", "net_income_growth", "asset_growth")
ROW_COLUMNS = ("bsns_year", "fs_div", "rcept_no", "stlm_dt", *AMOUNT_COLUMNS,
               "assets_prev", "equity_prev", "net_income_prev", "prev_source", "prev_rcept_no", "roe_basis", *RATIO_COLUMNS)

# 사람이 읽는 이름과 계산 규칙. 답(LLM 맥락)과 화면 설명이 같은 문구를 쓴다
LABELS = {
    "assets": "자산총계", "equity": "자본총계", "net_income": "당기순이익", "net_income_owners": "지배주주 순이익",
    "roe": "ROE", "roa": "ROA", "equity_ratio": "자기자본비율", "net_income_growth": "순이익 증가율", "asset_growth": "자산 증가율",
}
RULES = {
    "roe": "ROE = 순이익 ÷ 평균 자본총계(당기 말·전기 말). 연결은 지배주주 순이익",
    "roa": "ROA = 당기순이익 ÷ 평균 자산총계(당기 말·전기 말)",
    "equity_ratio": "자기자본비율 = 자본총계 ÷ 자산총계 (당기 말). BIS 자기자본비율(위험가중자산 기준 규제 비율)과 다른 값",   # 평가 f005: 답이 BIS와 구별하지 않음(2026-12-03)
    "net_income_growth": "순이익 증가율 = (당기순이익 − 전기순이익) ÷ |전기순이익|",
    "asset_growth": "자산 증가율 = (당기 말 자산총계 − 전기 말) ÷ 전기 말",
}
NO_DATA_NOTE = "재무 숫자가 없습니다. 사업보고서를 내지 않는 회사(감사보고서만)이거나, OpenDART 재무제표 API에 자료가 없는 회사입니다."
DISCLAIMER = "수치는 공시 그대로이며 투자 판단용이 아닙니다."


def ratio_rows(con: duckdb.DuckDBPyConnection, corp_code: str, fs_div: str | None = None,
               years: list[str] | None = None) -> list[dict]:
    """financial_ratio에서 한 회사의 행. 사업연도 오름차순, 같은 해는 CFS → OFS."""
    sql = f"SELECT {', '.join(ROW_COLUMNS)} FROM financial_ratio WHERE corp_code = ?"
    params: list = [corp_code]
    if fs_div:
        sql += " AND fs_div = ?"
        params.append(fs_div)
    if years:
        sql += f" AND bsns_year IN ({', '.join('?' for _ in years)})"
        params.extend(years)
    sql += " ORDER BY bsns_year, fs_div"
    cur = con.execute(sql, params)
    return [dict(zip(ROW_COLUMNS, r)) for r in cur.fetchall()]


def default_fs_div(role: str | None, available: list[str]) -> str | None:
    """처음 보여 줄 쪽. 지주는 연결(자회사 포함)이 뜻이 있고, 자회사는 별도만 있는 곳이 많다 (0015 결정 1)."""
    want = "CFS" if role == "holding" else "OFS"
    if want in available:
        return want
    return available[0] if available else None


def financial_table(con: duckdb.DuckDBPyConnection, corp_code: str) -> dict:
    """회사 페이지의 재무 표 한 벌. {default_fs_div, fs_divs: {CFS: [...], OFS: [...]}, note}."""
    role_row = con.execute("SELECT role FROM target_corp WHERE corp_code = ?", [corp_code]).fetchone()
    rows = ratio_rows(con, corp_code)
    by_div: dict[str, list[dict]] = {d: [r for r in rows if r["fs_div"] == d] for d in FS_DIV_LABELS}
    available = [d for d in FS_DIV_LABELS if by_div[d]]
    return {
        "corp_code": corp_code,
        "default_fs_div": default_fs_div(role_row[0] if role_row else None, available),
        "fs_divs": by_div,
        "fs_div_labels": FS_DIV_LABELS,
        "rules": RULES,
        "note": None if rows else NO_DATA_NOTE,
        "disclaimer": DISCLAIMER,
    }
