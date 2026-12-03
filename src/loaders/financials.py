"""재무제표 계정 적재 — fnlttSinglAcntAll 응답 → financial_account (0015 결정 2).

흐름
  collect_financials(src/loaders/collect.py)가 보고서 하나에 CFS·OFS 2건을 받아 원본(raw_api_response)에 저장하고
  바로 이 모듈의 upsert_financial_accounts로 표에 넣는다. 정규화 규칙을 바꾸면 rebuild_financials가 원본 전체에서 표를
  통째로 다시 만든다 (API 0건).

규칙
  - 응답 행에는 fs_div(연결/별도)가 없다. 요청 파라미터에서 가져온다. 원본에서 다시 만들 때는 request_key의 fs_div를 읽는다
  - 금액 문자열 → 정수는 src/collectors/financial.py의 parse_amount (빈 문자열 → NULL)
  - stlm_dt = bsns_year-12-31 (4대 금융지주와 자회사는 모두 12월 결산, periodic_reports.py와 같은 전제)
  - 멱등: 기본키 (rcept_no, fs_div, row_seq)에 ON CONFLICT DO UPDATE. row_seq는 응답 안 순서(0부터) — (sj_div, account_id, ord)는
    자본변동표에서 열마다 반복돼(하나금융지주 2025 CFS 96행) 한 행을 정하지 못한다(2026-12-03 테스트에서 발견). 정정본은 rcept_no가 달라 새 행이 되고,
    어느 것이 유효한지는 뷰 financial_account_current가 가장 큰 rcept_no로 고른다

    python -m src.loaders.financials rebuild      # 원본에서 표 다시 만들기 (노트북, dagster dev는 꺼 둔 상태로)
"""

from __future__ import annotations

import json
import sys
from datetime import date
from urllib.parse import parse_qs

import duckdb
import pandas as pd

from src.collectors.financial import (
    ACCOUNT_FIELDS,
    AMOUNT_FIELDS,
    ENDPOINT,
    FS_DIVS,
    parse_amount,
)
from src.loaders.duckdb_store import connect, transaction

# 표 칸 순서 (loaded_at 제외). 응답 칸 + fs_div·row_seq + stlm_dt
COLUMNS = ACCOUNT_FIELDS[:4] + ["fs_div", "row_seq"] + ACCOUNT_FIELDS[4:] + ["stlm_dt"]
KEY_COLUMNS = ("rcept_no", "fs_div", "row_seq")


def normalize_rows(body: dict, fs_div: str) -> list[dict]:
    """응답 본문의 list를 표 행으로. 금액은 정수(없으면 None), ord는 정수, stlm_dt는 사업연도 12월 31일.

    status 000이 아니거나 list가 비어 있으면 빈 목록. 013(데이터 없음)은 "그 회사는 이 보고서가 없다"는 뜻이라 행이 없는 것이 맞다.
    """
    if fs_div not in FS_DIVS:
        raise ValueError(f"fs_div는 {list(FS_DIVS)} 중 하나여야 합니다: {fs_div}")
    if body.get("status") != "000":
        return []
    out = []
    for seq, item in enumerate(body.get("list") or []):
        row = {k: item.get(k) for k in ACCOUNT_FIELDS}
        row["row_seq"] = seq
        for k in AMOUNT_FIELDS:
            row[k] = parse_amount(row[k])
        row["ord"] = int(row["ord"])
        row["fs_div"] = fs_div
        row["stlm_dt"] = date(int(row["bsns_year"]), 12, 31)
        out.append(row)
    return out


def upsert_financial_accounts(con: duckdb.DuckDBPyConnection, rows: list[dict]) -> int:
    """행을 financial_account에 넣는다. 같은 기본키면 덮어쓴다. 넣은 행 수를 돌려준다. 트랜잭션은 호출하는 쪽이 연다."""
    if not rows:
        return 0
    df = pd.DataFrame(rows, columns=COLUMNS)
    # 금액 칸은 None이 섞이면 pandas가 float로 바꿔 '1.0e13' 꼴이 된다 → 정수형(nullable)으로 고정
    for k in AMOUNT_FIELDS:
        df[k] = df[k].astype("Int64")
    updates = ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c not in KEY_COLUMNS)
    con.register("incoming_financial_account", df)
    try:
        con.execute(
            f"""
            INSERT INTO financial_account ({', '.join(COLUMNS)}, loaded_at)
            SELECT {', '.join(COLUMNS)}, now() FROM incoming_financial_account
            ON CONFLICT ({', '.join(KEY_COLUMNS)}) DO UPDATE SET {updates}, loaded_at = excluded.loaded_at
            """
        )
    finally:
        con.unregister("incoming_financial_account")
    return len(df)


def fs_div_of_key(request_key: str) -> str | None:
    """원본의 request_key(이름순 쿼리 문자열)에서 fs_div를 읽는다. 없으면 None."""
    values = parse_qs(request_key).get("fs_div")
    return values[0] if values else None


def rebuild_financials(con: duckdb.DuckDBPyConnection) -> dict:
    """raw_api_response의 fnlttSinglAcntAll 정상 응답 전체에서 financial_account를 비우고 다시 채운다 (API 0건).

    같은 (rcept_no, fs_div)가 원본에 두 번 있으면(파라미터만으로 저장한 것과 rcept_no까지 키에 넣은 것) 나중에 받은 것이 이긴다
    — upsert 순서가 fetched_at 오름차순이라 마지막이 남는다. duckdb_store.raw_bodies는 rcept_no만으로 중복을 걸러
    CFS·OFS 중 하나를 버리므로 여기서는 쓰지 않는다.
    """
    raws = con.execute(
        "SELECT request_key, body FROM raw_api_response WHERE endpoint = ? AND status = '000' ORDER BY fetched_at", [ENDPOINT]
    ).fetchall()
    rows, skipped = [], 0
    for request_key, body_text in raws:
        fs_div = fs_div_of_key(request_key)
        if fs_div not in FS_DIVS:
            skipped += 1
            continue
        rows.extend(normalize_rows(json.loads(body_text), fs_div))
    with transaction(con):
        con.execute("DELETE FROM financial_account")
        n = upsert_financial_accounts(con, rows)
    reports = con.execute("SELECT count(DISTINCT rcept_no) FROM financial_account").fetchone()[0]
    return {"responses": len(raws), "skipped_without_fs_div": skipped, "rows": n, "reports": reports}


def statements_without_assets(con: duckdb.DuckDBPyConnection) -> int:
    """유효한 재무제표(financial_account_current의 rcept_no × fs_div) 중 재무상태표에 자산총계(ifrs-full_Assets)가 없는 것의 수.
    0015 결정 3의 비율 계산이 이 계정을 전제로 하므로 Dagster 검사(financials_have_assets)가 경고로 알린다."""
    return con.execute(
        """
        SELECT count(*) FROM (SELECT DISTINCT rcept_no, fs_div FROM financial_account_current) r
        WHERE NOT EXISTS (
            SELECT 1 FROM financial_account_current f
            WHERE f.rcept_no = r.rcept_no AND f.fs_div = r.fs_div AND f.sj_div = 'BS' AND f.account_id = 'ifrs-full_Assets'
        )
        """
    ).fetchone()[0]


def main(argv: list[str]) -> None:
    if argv == ["rebuild"]:
        with connect() as con:
            print(rebuild_financials(con))
    else:
        sys.exit("사용법: python -m src.loaders.financials rebuild")


if __name__ == "__main__":
    main(sys.argv[1:])
