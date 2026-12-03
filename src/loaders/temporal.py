"""이중 시간축의 "닫기" 단계: valid_to와 superseded_by를 채운다 (docs/decisions/0005-temporal-model.md).

parse 단계는 보고서 하나만 보고 행을 만들므로 "언제까지 참이었나"를 모른다. 이 모듈은 테이블 전체를 보고
같은 회사의 다음 보고서와 비교해 닫는다. 모두 SQL이라 rebuild 때마다 몇 초 안에 다시 계산된다.

규칙 (스냅샷 테이블: investment, major_shareholder, executive)
1) superseded_by : 같은 보고서(회사·사업연도·보고서종류)의 여러 버전(원본, 정정본) 중 접수번호가 가장 큰 것이
                   최신이다. 나머지 버전의 행에 최신 접수번호를 적는다. 정정된 행은 남지만 조회에서 빠진다
2) valid_to      : 한 보고서의 행은 그 보고서 기준일(valid_from = stlm_dt)부터 같은 회사의 **다음 보고서 기준일**까지
                   참이다. 다음 보고서가 없으면 NULL(아직 유효). 보고서마다 값(지분율 등)이 바뀌므로 보고서 단위 행을
                   이어 붙이는 방식(snapshot chaining)이다. 그래서 "날짜 d 기준" 조회는 키마다 행 하나만 돌려준다
3) 임원 보정      : 다음 보고서에 그 사람이 없고 임기만료일(tenure_end_on)이 다음 기준일보다 이르면 임기만료일로 닫는다
4) 공시 끊김      : 회사가 다음 정기보고서를 기한까지 내지 않은 것이 공시 목록으로 확인되면, 그 구간에 걸친 행을
                   "다음 보고서가 왔어야 할 기준일"로 닫는다. 마지막 보고서 뒤로 멈춘 경우(2)로는 영원히 열림)와
                   몇 년 쉬었다 다시 낸 경우(2)로는 빈 기간 내내 유효)를 같이 막는다. 근거는 filing_gap 표 (rebuild_filing_gaps)

규칙 (변동 테이블: major_shareholder_change)
- valid_to = 같은 회사의 다음 변동일(change_on). 변동일이 있어 일 단위다. 같은 날 행이 여럿이면 같은 valid_to
- valid_from(= change_on)은 보고서 기준일보다 늦을 수 있다. 사업보고서는 기준일 석 달 뒤에 내므로 그 사이 변동도 실린다

사람 병합 (결정 0006 개정)
- DART 원문의 오타(출생월 01↔10, 성별)로 같은 사람이 person_id 둘로 갈라진 경우, 사람이 확인한 쌍을 config/person_merges.csv에 적는다.
  어느 id를 기준으로 삼을지는 코드가 정한다: 행이 많은 쪽, 같으면 더 최근 보고서에 나온 쪽. 재실행해도 같은 결과가 나온다

"언제부터 그 관계였나"(최초 취득일, 임원 선임 시점)는 valid_from이 아니라 별도 컬럼(frst_acqs_de, tenure_start_on)이다.
valid_from을 그 날짜로 두면 연속된 보고서의 행이 겹쳐서 시점 조회가 행을 여러 개 돌려준다 (B 단계의 설계를 E에서 고침).
"""

import csv
from pathlib import Path

import duckdb

from src.loaders.periodic_reports import PERIODIC_REPORT_RE

MERGES_PATH = Path(__file__).resolve().parents[2] / "config" / "person_merges.csv"

# 스냅샷 테이블(보고서 단위 행)마다 (접수번호 열, 회사 열). 닫기 규칙 1)·2)는 이 두 열만 알면 된다
SNAPSHOT_TABLES = {
    "investment": ("rcept_no", "investor_corp_code"),
    "major_shareholder": ("source_rcept_no", "corp_code"),
    "executive": ("source_rcept_no", "corp_code"),
    "concurrent_position": ("source_rcept_no", "holding_corp_code"),
}


def mark_superseded(con: duckdb.DuckDBPyConnection, table: str, rcept_col: str, corp_col: str) -> int:
    """같은 보고서의 옛 버전 행에 최신 버전 접수번호를 적는다. 적은 행 수를 돌려준다."""
    con.execute(f"UPDATE {table} SET superseded_by = NULL")
    con.execute(
        f"""
        UPDATE {table} SET superseded_by = v.latest
        FROM (SELECT {corp_col} AS corp, bsns_year, reprt_code, max({rcept_col}) AS latest
              FROM {table} GROUP BY 1, 2, 3) v
        WHERE {table}.{corp_col} = v.corp AND {table}.bsns_year = v.bsns_year AND {table}.reprt_code = v.reprt_code
          AND {table}.{rcept_col} < v.latest
        """
    )
    return con.execute(f"SELECT count(*) FROM {table} WHERE superseded_by IS NOT NULL").fetchone()[0]


def chain_snapshots(con: duckdb.DuckDBPyConnection, table: str, corp_col: str) -> None:
    """valid_to = 같은 회사의 다음 보고서 기준일. 정정된(superseded) 행은 valid_to를 비워 둔다."""
    con.execute(f"UPDATE {table} SET valid_to = NULL")
    con.execute(
        f"""
        WITH reports AS (SELECT DISTINCT {corp_col} AS corp, stlm_dt FROM {table} WHERE superseded_by IS NULL AND stlm_dt IS NOT NULL),
             nxt AS (SELECT corp, stlm_dt, lead(stlm_dt) OVER (PARTITION BY corp ORDER BY stlm_dt) AS next_dt FROM reports)
        UPDATE {table} SET valid_to = nxt.next_dt
        FROM nxt
        WHERE {table}.{corp_col} = nxt.corp AND {table}.stlm_dt = nxt.stlm_dt AND {table}.superseded_by IS NULL
        """
    )


def close_snapshot(con: duckdb.DuckDBPyConnection, table: str) -> int:
    """스냅샷 테이블 하나를 닫는다: 규칙 1) superseded_by, 2) valid_to. 정정된(superseded) 행 수를 돌려준다."""
    rcept_col, corp_col = SNAPSHOT_TABLES[table]
    superseded = mark_superseded(con, table, rcept_col, corp_col)
    chain_snapshots(con, table, corp_col)
    return superseded


# 정기보고서 제출 기한(기준일 뒤 일수). 자본시장법: 사업보고서 90일, 반기·분기보고서 45일
ANNUAL_DEADLINE_DAYS = 90
INTERIM_DEADLINE_DAYS = 45


def rebuild_filing_gaps(con: duckdb.DuckDBPyConnection) -> int:
    """공시 목록에서 정기보고서가 끊긴 구간을 찾아 filing_gap 표를 다시 만든다. 행 수를 돌려준다.

    회사의 정기보고서 기준일(보고서명 '(2024.03)', 정정본 포함)을 차례로 놓고, 기준일 p마다
    - 다음 기준일(expected_period) = 그때까지(p 포함) 반기·분기보고서를 낸 적이 있으면 석 달 뒤, 없으면 1년 뒤.
      "그때까지"로 보는 까닭: 사업보고서만 내다가 나중에 상장해 분기보고서를 내기 시작한 회사의 예전 해를 구멍으로 보지 않으려고
    - 제출 기한(deadline) = 다음 기준일 + 90일(12월, 사업보고서) 또는 45일(반기·분기)
    - 실제 다음 기준일(next_period)이 expected_period보다 늦거나 없고, 아래 두 조건을 모두 채우면 끊긴 구간 한 줄
      · 그 회사의 마지막 공시 접수일(checked_through)이 기한보다 뒤다. 회사가 기한 뒤에도 다른 공시(감사보고서 등)를
        냈고 우리가 그것까지 모았다는 뜻이라, "정기보고서만 안 냈다"고 말할 수 있다. 모든 회사 중 최댓값을 쓰면
        한 회사의 수집이 늦어졌을 때(2026-12-03 KB라이프생명, 8월 뒤 공시가 없음) 끊김으로 잘못 잡는다
      · expected_period가 공시 목록의 첫 접수일(collected_from) 이후다. 공시 목록은 2021-01부터 모으므로 그 앞 보고서는
        냈어도 보이지 않는다. 2021년 뒤 낸 정정본으로 2017년 보고서만 들어온 하나은행·하나금융지주를 잘못 잡았다

    "지금 날짜"가 아니라 공시 목록의 접수일과 비교한다. 같은 DB에서 다시 돌리면 같은 결과가 나오고,
    늦게 낸 보고서가 다음 수집에 들어오면 다음 rebuild에서 구간이 바뀌거나 빠진다.
    한계: 공시를 하나도 내지 않게 된 회사(문을 닫았거나 공시 의무가 없어짐)는 checked_through가 기한을 넘지 않아 잡지 못한다.
    """
    con.execute("DELETE FROM filing_gap")
    con.execute(
        f"""
        INSERT INTO filing_gap
        WITH periodic AS (
            SELECT corp_code, rcept_no, report_nm,
                   regexp_extract(report_nm, ?, 1) AS kind,
                   CAST(last_day(make_date(CAST(regexp_extract(report_nm, ?, 2) AS INTEGER),
                                           CAST(regexp_extract(report_nm, ?, 3) AS INTEGER), 1)) AS DATE) AS period
            FROM disclosure WHERE regexp_matches(report_nm, ?)
        ),
        periods AS (
            SELECT corp_code, period, bool_or(kind <> '사업') AS interim,
                   arg_max(rcept_no, rcept_no) AS rcept_no, arg_max(report_nm, rcept_no) AS report_nm
            FROM periodic GROUP BY corp_code, period
        ),
        seq AS (
            SELECT *, lead(period) OVER w AS next_period,
                   bool_or(interim) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS interim_so_far
            FROM periods WINDOW w AS (PARTITION BY corp_code ORDER BY period)
        ),
        expected AS (
            SELECT *, CAST(last_day(period + CASE WHEN interim_so_far THEN INTERVAL 3 MONTH ELSE INTERVAL 12 MONTH END) AS DATE)
                          AS expected_period
            FROM seq
        ),
        gaps AS (
            SELECT *, CAST(expected_period + CASE WHEN month(expected_period) = 12 THEN {ANNUAL_DEADLINE_DAYS}
                                                  ELSE {INTERIM_DEADLINE_DAYS} END * INTERVAL 1 DAY AS DATE) AS deadline
            FROM expected WHERE next_period IS NULL OR next_period > expected_period
        )
        SELECT g.corp_code, g.period, g.rcept_no, g.report_nm, g.expected_period, g.deadline, g.next_period,
               h.checked_through, now()
        FROM gaps g
        JOIN (SELECT corp_code, max(rcept_dt) AS checked_through FROM disclosure GROUP BY corp_code) h USING (corp_code)
        CROSS JOIN (SELECT min(rcept_dt) AS collected_from FROM disclosure) f
        WHERE g.deadline < h.checked_through AND g.expected_period >= f.collected_from
        """,
        [PERIODIC_REPORT_RE.pattern] * 4,
    )
    return con.execute("SELECT count(*) FROM filing_gap").fetchone()[0]


def close_filing_gaps(con: duckdb.DuckDBPyConnection, table: str) -> int:
    """규칙 4) 끊긴 구간(filing_gap)에 걸친 행을 그 구간의 expected_period로 닫는다. 닫은 행 수를 돌려준다.

    "걸친 행" = valid_from < expected_period 이고 valid_to가 없거나 expected_period보다 늦은 행.
    행이 구멍 앞 보고서보다 일찍 시작했어도(예: 1분기 보고서에 최대주주 표가 없어 2023-12-31 행이 이어짐) 걸치면 닫는다.
    구멍이 여럿이면 가장 이른 expected_period로 닫는다.

    rebuild_filing_gaps 뒤에, 그리고 임원 보정(규칙 3) 뒤에 부른다. 임원 보정은 "다음 보고서에 그 사람이 없음"을
    근거로 쓰는데, 다음 보고서가 없으면 그 근거가 없기 때문이다 (다시 낸 경우의 보정은 그대로 두고, 더 이르면 그 날짜가 남는다).
    """
    _, corp_col = SNAPSHOT_TABLES[table]
    rows = con.execute(
        f"""
        UPDATE {table} SET valid_to = (
            SELECT min(g.expected_period) FROM filing_gap g
            WHERE g.corp_code = {table}.{corp_col} AND g.expected_period > {table}.valid_from
              AND ({table}.valid_to IS NULL OR {table}.valid_to > g.expected_period)
        )
        WHERE {table}.superseded_by IS NULL AND EXISTS (
            SELECT 1 FROM filing_gap g
            WHERE g.corp_code = {table}.{corp_col} AND g.expected_period > {table}.valid_from
              AND ({table}.valid_to IS NULL OR {table}.valid_to > g.expected_period)
        )
        RETURNING 1
        """
    ).fetchall()
    return len(rows)


def close_executive_tenures(con: duckdb.DuckDBPyConnection) -> int:
    """다음 보고서에 없는 임원은 임기만료일이 더 이르면 그 날짜로 닫는다. 보정한 행 수를 돌려준다."""
    rows = con.execute(
        """
        UPDATE executive SET valid_to = tenure_end_on
        WHERE superseded_by IS NULL AND valid_to IS NOT NULL AND tenure_end_on IS NOT NULL
          AND tenure_end_on > valid_from AND tenure_end_on < valid_to
          AND NOT EXISTS (
              SELECT 1 FROM executive n
              WHERE n.corp_code = executive.corp_code AND n.stlm_dt = executive.valid_to
                AND n.superseded_by IS NULL AND n.person_id = executive.person_id
          )
        RETURNING 1
        """
    ).fetchall()
    return len(rows)


def chain_changes(con: duckdb.DuckDBPyConnection) -> None:
    """major_shareholder_change.valid_to = 같은 회사의 다음 변동일.

    "다음 행"이 아니라 "다음 날짜"다. 같은 날 변동 행이 둘 이상이면(이름 표기가 달라 중복 제거를 빠져나갔거나,
    실제로 같은 날 두 사건) 모두 그 다음 날짜로 닫혀야 valid_to = valid_from인 행이 생기지 않는다.
    """
    con.execute("UPDATE major_shareholder_change SET valid_to = NULL")
    con.execute(
        """
        WITH dates AS (SELECT DISTINCT corp_code, change_on FROM major_shareholder_change),
             nxt AS (SELECT corp_code, change_on, lead(change_on) OVER (PARTITION BY corp_code ORDER BY change_on) AS next_on FROM dates)
        UPDATE major_shareholder_change SET valid_to = nxt.next_on
        FROM nxt
        WHERE major_shareholder_change.corp_code = nxt.corp_code AND major_shareholder_change.change_on = nxt.change_on
        """
    )


def load_person_merges(path: Path = MERGES_PATH) -> list[set[str]]:
    """config/person_merges.csv의 쌍을 묶음(set)으로. a-b, b-c처럼 이어지면 한 묶음."""
    if not path.exists():
        return []
    groups: list[set[str]] = []
    with path.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            a, b = row["person_id_a"], row["person_id_b"]
            joined = [g for g in groups if a in g or b in g]
            merged = {a, b}.union(*joined)
            groups = [g for g in groups if g not in joined] + [merged]
    return groups


def apply_person_merges(con: duckdb.DuckDBPyConnection, groups: list[set[str]] | None = None) -> int:
    """묶음마다 기준 person_id를 정해 executive.person_id를 그 값으로 바꾼다. 바꾼 행 수를 돌려준다.

    기준 = (정정되지 않은 행 수, 가장 최근 기준일)이 큰 id. 원래 id는 nm·birth_ym·sexdstn에서 언제든 다시 계산할 수 있다.
    """
    if groups is None:
        groups = load_person_merges()
    changed = 0
    for group in groups:
        ids = sorted(group)
        ranked = con.execute(
            "SELECT person_id, count(*) AS n, max(stlm_dt) AS latest FROM executive "
            "WHERE person_id IN (SELECT UNNEST(?)) AND superseded_by IS NULL GROUP BY 1 ORDER BY n DESC, latest DESC, person_id",
            [ids],
        ).fetchall()
        if not ranked:
            continue
        canonical = ranked[0][0]
        others = [i for i in ids if i != canonical]
        if others:
            changed += len(con.execute(
                "UPDATE executive SET person_id = ? WHERE person_id IN (SELECT UNNEST(?)) RETURNING 1", [canonical, others]
            ).fetchall())
    return changed


def rebuild_person(con: duckdb.DuckDBPyConnection) -> int:
    """executive의 (이름, 생년월, 성별)마다 person 행 하나. 결정 0006. 행 수를 돌려준다.

    birth_ym·sexdstn은 person_id에서 다시 읽는다. 병합된 사람은 행마다 값이 다를 수 있어 any_value로는 결과가 흔들린다.
    """
    con.execute("DELETE FROM person")
    con.execute(
        """
        INSERT INTO person (person_id, nm, birth_ym, sexdstn, first_seen, last_seen, corp_count, loaded_at)
        SELECT person_id, any_value(nm),
               nullif(split_part(person_id, '|', 2), '?'), nullif(split_part(person_id, '|', 3), '?'),
               min(coalesce(tenure_start_on, valid_from)), max(coalesce(valid_to, stlm_dt)),
               count(DISTINCT corp_code), now()
        FROM executive WHERE superseded_by IS NULL
        GROUP BY person_id
        """
    )
    return con.execute("SELECT count(*) FROM person").fetchone()[0]


def close_investments(con: duckdb.DuckDBPyConnection) -> dict:
    stats = {"investment_superseded": close_snapshot(con, "investment")}
    stats["filing_gap"] = rebuild_filing_gaps(con)
    stats["investment_closed_by_filing_gap"] = close_filing_gaps(con, "investment")
    return stats


def close_relations(con: duckdb.DuckDBPyConnection) -> dict:
    """관계 테이블을 닫고 사람을 만든다. concurrent_position은 rebuild_concurrent_positions가 스스로 닫는다."""
    stats = {f"{table}_superseded": close_snapshot(con, table) for table in ("major_shareholder", "executive")}
    stats["executive_closed_by_tenure_end"] = close_executive_tenures(con)
    stats["filing_gap"] = rebuild_filing_gaps(con)
    for table in ("major_shareholder", "executive"):
        stats[f"{table}_closed_by_filing_gap"] = close_filing_gaps(con, table)
    chain_changes(con)
    stats["person_merged_rows"] = apply_person_merges(con)
    stats["person"] = rebuild_person(con)
    return stats
