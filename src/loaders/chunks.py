"""document_section → chunk 테이블. 자르는 규칙은 src/loaders/chunking.py, 여기는 DuckDB 읽기·쓰기와 CLI.

멱등성: build는 같은 (전략, 접수번호)의 조각을 지우고 다시 넣는다. 재실행해도 중복이 없다.
기본은 본문 파일({rcept_no}.xml)만 자른다. 첨부(감사보고서 등)는 --attachments를 주면 함께 자른다.
예외 하나(2026-12-07): 본문에 재무제표 주석이 없는 보고서(주석을 첨부 감사보고서에만 실은 경우, 케이비캐피탈 2025.12)는
--attachments 없이도 첨부 감사보고서·연결감사보고서의 주석(is_note) 절만 함께 자른다. 보고서마다 build_chunks 안에서 자동으로 정하므로
Dagster chunks 자산도 같은 규칙을 탄다. 다른 첨부 절(감사의견 등)은 본문과 겹치므로 자르지 않는다.
"본문에 주석이 없다"는 접수번호 하나가 아니라 보고서 묶음(같은 회사의 원본 + [기재정정] 같은 정정본, report_family) 단위로 본다 — 원본은 첨부에만,
정정본은 본문에 주석을 실은 경우(케이비캐피탈: 원본 3/13은 0자, 정정 3/31은 본문에 있음) 검색기는 최신 판을 앞세우므로 첨부를 빌릴 필요가 없다.
평가 세트 근거 보고서만 자르려면 --from-eval (eval/questions.jsonl의 evidence_rcept_no 모음, 2026-11-24 사용자 결정).

CLI (저장소 루트에서, API 호출 없음):
    python -m src.loaders.chunks build --strategy section --from-eval            # 평가 세트 근거 보고서를 section 전략으로
    python -m src.loaders.chunks build --strategy all --rcept 20260313000815    # 한 보고서를 세 전략 모두
    python -m src.loaders.chunks build --strategy section --kind 11011          # 파싱된 사업보고서 전부
    python -m src.loaders.chunks stats                                          # 전략별 조각 수·길이 분포·표/글 비율
    python -m src.loaders.chunks show 20260313000815 --strategy section --section "임원" --limit 5
    python -m src.loaders.chunks note-gap                                       # 본문 주석이 비어 있고 주석이 첨부에만 있는 보고서
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import duckdb

from src.loaders.chunking import MAX_CHARS, STRATEGIES, Chunk, DocMeta, SectionData, chunk_sections
from src.loaders.duckdb_store import REPO_ROOT, connect

DEFAULT_QUESTIONS = REPO_ROOT / "eval" / "questions.jsonl"


def load_sections(con: duckdb.DuckDBPyConnection, rcept_no: str, file_name: str, notes_only: bool = False) -> list[SectionData]:
    """한 파일의 절. notes_only면 재무제표 주석(is_note) 절만 — 본문 주석이 비어 있어 첨부 감사보고서에서 주석만 빌려올 때."""
    rows = con.execute(
        """SELECT section_id, path, title, is_note, text, tables FROM document_section
           WHERE rcept_no = ? AND file_name = ? AND (char_count > 0 OR table_count > 0) AND (NOT ? OR is_note) ORDER BY section_id""",
        [rcept_no, file_name, notes_only],
    ).fetchall()
    return [SectionData(r[0], r[1], r[2], bool(r[3]), r[4] or "", json.loads(r[5]) if r[5] else []) for r in rows]


def doc_meta(con: duckdb.DuckDBPyConnection, rcept_no: str, file_name: str) -> DocMeta:
    row = con.execute("SELECT corp_code, corp_name, report_nm FROM disclosure WHERE rcept_no = ?", [rcept_no]).fetchone()
    corp_code, corp_name, report_nm = row if row else (None, None, None)
    return DocMeta(rcept_no, file_name, corp_code, corp_name, report_nm)


NOTE_GAP_THRESHOLD = 1000  # 본문 주석 글자가 이보다 적으면 "본문에 주석이 없다"로 본다 (케이비캐피탈 2025.12는 0자)
NOTE_FALLBACK_KINDS = ("감사보고서", "연결감사보고서")  # 본문 주석이 없을 때 주석을 빌려오는 첨부의 doc_kind_name
REPORT_TAG_RE = r"^(\[[^\]]*\]\s*)*"  # 보고서명 앞의 '[기재정정]'·'[첨부정정]' 꼬리표 (DuckDB regexp_replace용)


def report_family(con: duckdb.DuckDBPyConnection, rcept_no: str) -> list[str]:
    """같은 보고서의 모든 판(원본 + 정정본) 접수번호, 오름차순. disclosure에서 같은 corp_code이고 report_nm이 앞의 [꼬리표]만 빼고 같은 것.

    '사업보고서 (2025.12)'와 '[기재정정]사업보고서 (2025.12)'가 한 묶음. 접수번호가 disclosure에 없으면 자기 자신만.
    """
    rows = con.execute(
        """SELECT d2.rcept_no FROM disclosure d1 JOIN disclosure d2
             ON d2.corp_code = d1.corp_code AND regexp_replace(d2.report_nm, ?, '') = regexp_replace(d1.report_nm, ?, '')
           WHERE d1.rcept_no = ? ORDER BY d2.rcept_no""",
        [REPORT_TAG_RE, REPORT_TAG_RE, rcept_no],
    ).fetchall()
    return [r[0] for r in rows] or [rcept_no]


def main_note_chars(con: duckdb.DuckDBPyConnection, rcept_nos: list[str]) -> dict[str, int]:
    """접수번호별 본문 파일({rcept_no}.xml)의 주석(is_note) 글자 수. 파싱되지 않은 접수번호는 빠진다."""
    rows = con.execute(
        """SELECT rcept_no, coalesce(sum(CASE WHEN is_note THEN char_count ELSE 0 END), 0) FROM document_section
           WHERE file_name = rcept_no || '.xml' AND rcept_no IN (SELECT unnest(?::VARCHAR[])) GROUP BY rcept_no""",
        [rcept_nos],
    ).fetchall()
    return {r[0]: int(r[1]) for r in rows}


def note_sibling(con: duckdb.DuckDBPyConnection, rcept_no: str, threshold: int = NOTE_GAP_THRESHOLD) -> str | None:
    """이 보고서의 본문 주석이 threshold 미만인데 같은 묶음의 다른 판 본문에는 주석이 있으면 그 판의 접수번호(가장 최신). 아니면 None."""
    chars = main_note_chars(con, report_family(con, rcept_no))
    if chars.get(rcept_no, 0) >= threshold:
        return None
    with_note = [r for r, n in chars.items() if r != rcept_no and n >= threshold]
    return max(with_note) if with_note else None


def note_fallback_files(con: duckdb.DuckDBPyConnection, rcept_no: str, threshold: int = NOTE_GAP_THRESHOLD) -> list[str]:
    """보고서 묶음(원본+정정본) 어느 판의 본문에도 주석(is_note) 글자가 threshold 이상 없으면, 이 접수번호의 첨부 감사보고서·연결감사보고서 중
    주석 절이 있는 파일 이름을 돌려준다.

    본문에 주석이 있으면 빈 목록 — 첨부 감사보고서의 주석은 본문 주석과 같은 내용이라 둘 다 자르면 조각이 두 배로 겹친다. 다른 판의 본문에 있을 때도
    빈 목록 — 검색기는 최신 판을 앞세우고(0010 12차) 같은 회사·같은 내용이라, 원본에 첨부를 빌려 넣으면 겹침만 생긴다(note_sibling).
    첨부 쪽 is_note는 파서가 경로 "재무제표 > 주석"으로 판정한다 (document_parser.NOTE_PATH_RE). 주석이 첨부에도 없으면 빈 목록.
    """
    chars = main_note_chars(con, report_family(con, rcept_no))
    if max(chars.values(), default=0) >= threshold:
        return []
    rows = con.execute(
        """SELECT DISTINCT file_name FROM document_section
           WHERE rcept_no = ? AND file_name <> ? AND is_note AND doc_kind_name IN (SELECT unnest(?::VARCHAR[])) ORDER BY file_name""",
        [rcept_no, f"{rcept_no}.xml", list(NOTE_FALLBACK_KINDS)],
    ).fetchall()
    return [r[0] for r in rows]


def files_of(con: duckdb.DuckDBPyConnection, rcept_no: str, attachments: bool) -> list[tuple[str, bool]]:
    """자를 파일 목록 [(file_name, notes_only)]. 기본은 본문 하나 + (본문 주석이 없을 때만) 첨부 감사보고서의 주석 절.
    attachments=True면 첨부 파일 전부를 통째로."""
    if attachments:
        rows = con.execute("SELECT DISTINCT file_name FROM document_section WHERE rcept_no = ? ORDER BY file_name", [rcept_no]).fetchall()
        return [(r[0], False) for r in rows]
    main = f"{rcept_no}.xml"
    n = con.execute("SELECT count(*) FROM document_section WHERE rcept_no = ? AND file_name = ?", [rcept_no, main]).fetchone()[0]
    if not n:
        return []
    return [(main, False)] + [(f, True) for f in note_fallback_files(con, rcept_no)]


def chunk_rows(meta: DocMeta, chunks: list[Chunk]) -> list[list]:
    return [[f"{c.strategy}:{meta.rcept_no}:{meta.file_name}:{c.seq}", c.strategy, meta.rcept_no, meta.file_name, c.seq, c.section_id,
             meta.corp_code, meta.corp_name, meta.report_nm, c.path, c.is_note, c.kind, c.table_index, c.text, c.embed_text,
             c.char_count, c.text_hash()] for c in chunks]


def build_chunks(con: duckdb.DuckDBPyConnection, rcept_nos: list[str], strategies: list[str], attachments: bool = False,
                 max_chars: int = MAX_CHARS) -> dict:
    """접수번호들을 전략별로 잘라 chunk 테이블에 넣는다.

    돌려주는 값: {"documents", "files", "chunks": {전략: 수}, "no_sections": [...], "note_fallback": [...], "note_in_sibling": {접수번호: 주석 있는 판}}.
    note_fallback은 본문 주석이 없어 첨부 감사보고서의 주석 절을 함께 자른 접수번호 (files_of 참조). note_in_sibling은 본문 주석은 없지만 같은 보고서의
    다른 판 본문에 있어 첨부를 빌리지 않은 접수번호와 그 판 (note_sibling 참조).
    """
    for s in strategies:
        if s not in STRATEGIES:
            raise ValueError(f"모르는 전략: {s}")
    stats = {"documents": len(rcept_nos), "files": 0, "chunks": {s: 0 for s in strategies}, "no_sections": [], "note_fallback": [],
             "note_in_sibling": {}}
    con.begin()
    try:
        for rcept_no in rcept_nos:
            files = files_of(con, rcept_no, attachments)
            if not files:
                stats["no_sections"].append(rcept_no)
                continue
            for strategy in strategies:
                con.execute("DELETE FROM chunk WHERE strategy = ? AND rcept_no = ?", [strategy, rcept_no])
            if any(notes_only for _, notes_only in files):
                stats["note_fallback"].append(rcept_no)
            elif not attachments and (sibling := note_sibling(con, rcept_no)):
                stats["note_in_sibling"][rcept_no] = sibling
            for file_name, notes_only in files:
                meta = doc_meta(con, rcept_no, file_name)
                sections = load_sections(con, rcept_no, file_name, notes_only)
                stats["files"] += 1
                for strategy in strategies:
                    chunks = chunk_sections(meta, sections, strategy, max_chars)
                    rows = chunk_rows(meta, chunks)
                    if rows:
                        con.executemany("INSERT INTO chunk VALUES (" + ",".join("?" * 17) + ", now())", rows)
                    stats["chunks"][strategy] += len(rows)
        con.commit()
    except Exception:
        con.rollback()
        raise
    return stats


def eval_rcept_nos(path: Path = DEFAULT_QUESTIONS) -> list[str]:
    """평가 세트(ready 질문)의 근거 접수번호 모음. 정렬해서 돌려준다. CLI `build --from-eval`(평가용 조각만 먼저 만들 때)에서만 쓰여 eval을 늦게 가져온다."""
    from eval.questions import load_questions
    out: set[str] = set()
    for q in load_questions(path):
        if q.is_ready:
            out.update(q.evidence_rcept_no or [])
    return sorted(out)


def parsed_rcept_nos(con: duckdb.DuckDBPyConnection, reprt_code: str | None) -> list[str]:
    """파싱된 보고서 접수번호. reprt_code(11011 사업보고서 등)를 주면 그 종류만 (disclosure.report_nm으로 판별)."""
    from src.loaders.periodic_reports import periodic_report_key
    rows = con.execute(
        """SELECT DISTINCT s.rcept_no, d.report_nm FROM document_section s LEFT JOIN disclosure d USING (rcept_no) ORDER BY s.rcept_no"""
    ).fetchall()
    out = []
    for rcept_no, report_nm in rows:
        if reprt_code:
            key = periodic_report_key(report_nm or "")
            if not key or key[1] != reprt_code:
                continue
        out.append(rcept_no)
    return out


def unchunked_rcept_nos(con: duckdb.DuckDBPyConnection, strategy: str) -> list[str]:
    """섹션(document_section)은 있지만 이 전략의 조각이 없는 보고서 접수번호. 새 원문만 자를 때 쓴다 (chunks 자산)."""
    rows = con.execute(
        """SELECT DISTINCT s.rcept_no FROM document_section s
           WHERE NOT EXISTS (SELECT 1 FROM chunk c WHERE c.rcept_no = s.rcept_no AND c.strategy = ?)
           ORDER BY s.rcept_no""",
        [strategy],
    ).fetchall()
    return [r[0] for r in rows]


def chunk_stats(con: duckdb.DuckDBPyConnection) -> list[dict]:
    rows = con.execute(
        """SELECT strategy, count(*), count(DISTINCT rcept_no), sum(CASE WHEN kind = 'table' THEN 1 ELSE 0 END),
                  sum(CASE WHEN is_note THEN 1 ELSE 0 END), avg(char_count), min(char_count), max(char_count),
                  quantile_cont(char_count, 0.5), sum(char_count)
           FROM chunk GROUP BY strategy ORDER BY strategy"""
    ).fetchall()
    return [{"strategy": r[0], "chunks": r[1], "documents": r[2], "tables": r[3], "notes": r[4], "avg_chars": round(r[5] or 0),
             "min_chars": r[6], "max_chars": r[7], "median_chars": round(r[8] or 0), "total_chars": r[9]} for r in rows]


def print_stats(con: duckdb.DuckDBPyConnection) -> None:
    rows = chunk_stats(con)
    if not rows:
        print("조각이 없습니다. 먼저 build를 실행하세요.")
        return
    print(f"{'전략':<14}{'조각':>8}{'보고서':>6}{'표 조각':>8}{'주석 조각':>9}{'평균자':>7}{'중앙자':>7}{'최대자':>7}{'총 글자':>12}")
    for r in rows:
        print(f"{r['strategy']:<14}{r['chunks']:>8,}{r['documents']:>6}{r['tables']:>8,}{r['notes']:>9,}{r['avg_chars']:>7}"
              f"{r['median_chars']:>7}{r['max_chars']:>7}{r['total_chars']:>12,}")
    # 길이 분포: 200자 단위 막대 (전략별)
    for r in rows:
        hist = con.execute(
            """SELECT CAST(floor(char_count / 200) * 200 AS INTEGER) AS b, count(*) FROM chunk WHERE strategy = ? GROUP BY b ORDER BY b""",
            [r["strategy"]],
        ).fetchall()
        print(f"\n[{r['strategy']}] 길이 분포 (200자 단위)")
        top = max(n for _, n in hist) or 1
        for b, n in hist:
            print(f"  {b:>5}~{b + 199:<5} {n:>7,} {'#' * max(1, round(40 * n / top))}")

def note_gap(con: duckdb.DuckDBPyConnection, threshold: int = NOTE_GAP_THRESHOLD) -> list[dict]:
    """보고서별로 본문 파일의 주석(is_note) 글자 수와, 첨부 파일 안 "주석" 절(제목이 주석으로 시작하는 절과 그 아래)의 글자 수를 센다.

    조각은 본문만 자르므로(--attachments 기본 꺼짐) 본문 주석이 비어 있으면 그 보고서의 주석 질문은 답할 근거가 없다.
    첨부의 "주석" 절은 is_note 대신 제목으로 어림한다 — 파서의 판정(NOTE_PATH_RE "재무제표 > 주석")과 독립적인 교차 확인이 되고,
    파서를 고치기 전에 파싱한 행에서도 같은 답이 나온다. 진단용이라 이 어림으로 충분하다.
    돌려주는 값은 본문 주석이 threshold자 미만인 보고서만, 접수번호 순. 각 줄: rcept_no, corp_name, report_nm, main_note_chars,
    attachments = [{file_name, doc_kind_name, note_chars, note_sections, note_titles(최상위 "주석" 절 제목들)}],
    other_versions = [{rcept_no, main_note_chars}](같은 보고서의 파싱된 다른 판, report_family), note_in_sibling(그중 본문 주석이 threshold 이상인 판이 있으면 그 접수번호).
    note_in_sibling이 있는 보고서는 build_chunks가 첨부를 빌리지 않는다 — "주석 없음"은 접수번호가 아니라 보고서 묶음 단위의 판정이다.
    """
    rows = con.execute(
        """WITH main AS (
               SELECT rcept_no, sum(CASE WHEN is_note THEN char_count ELSE 0 END) AS note_chars
               FROM document_section WHERE file_name = rcept_no || '.xml' GROUP BY rcept_no),
           att AS (
               SELECT rcept_no, file_name, any_value(doc_kind_name) AS doc_kind_name,
                      sum(CASE WHEN path LIKE '주석%' OR path LIKE '%> 주석%' THEN char_count ELSE 0 END) AS note_chars,
                      sum(CASE WHEN path LIKE '주석%' OR path LIKE '%> 주석%' THEN 1 ELSE 0 END) AS note_sections,
                      list(DISTINCT title) FILTER (WHERE title LIKE '주석%' AND depth <= 1) AS note_titles
               FROM document_section WHERE file_name <> rcept_no || '.xml' GROUP BY rcept_no, file_name)
           SELECT m.rcept_no, d.corp_name, d.report_nm, m.note_chars,
                  a.file_name, a.doc_kind_name, a.note_chars, a.note_sections, a.note_titles
           FROM main m LEFT JOIN disclosure d USING (rcept_no) LEFT JOIN att a USING (rcept_no)
           WHERE m.note_chars < ? ORDER BY m.rcept_no, a.file_name""",
        [threshold],
    ).fetchall()
    out: dict[str, dict] = {}
    for rcept_no, corp_name, report_nm, main_chars, file_name, kind_name, a_chars, a_secs, a_titles in rows:
        rec = out.setdefault(rcept_no, {"rcept_no": rcept_no, "corp_name": corp_name, "report_nm": report_nm,
                                        "main_note_chars": int(main_chars or 0), "attachments": []})
        if file_name:
            rec["attachments"].append({"file_name": file_name, "doc_kind_name": kind_name, "note_chars": int(a_chars or 0),
                                       "note_sections": int(a_secs or 0), "note_titles": list(a_titles or [])})
    for rec in out.values():
        others = main_note_chars(con, [r for r in report_family(con, rec["rcept_no"]) if r != rec["rcept_no"]])
        rec["other_versions"] = [{"rcept_no": r, "main_note_chars": n} for r, n in sorted(others.items())]
        with_note = [r for r, n in others.items() if n >= threshold]
        rec["note_in_sibling"] = max(with_note) if with_note else None
    return list(out.values())


def print_note_gap(con: duckdb.DuckDBPyConnection, threshold: int) -> None:
    recs = note_gap(con, threshold)
    total = con.execute("SELECT count(DISTINCT rcept_no) FROM document_section").fetchone()[0]
    print(f"파싱된 보고서 {total}개 중 본문 주석이 {threshold:,}자 미만인 보고서 {len(recs)}개")
    if not recs:
        return
    with_att = [r for r in recs if any(a["note_chars"] > 0 for a in r["attachments"])]
    sibling = [r for r in recs if r["note_in_sibling"]]
    print(f"  그중 첨부에 '주석' 절이 있는 보고서 {len(with_att)}개, 첨부에도 없는 보고서 {len(recs) - len(with_att)}개")
    print(f"  같은 보고서의 다른 판 본문에 주석이 있는 보고서 {len(sibling)}개 (첨부를 빌리지 않음 — 검색기가 최신 판을 앞세운다)")
    borrow = [r for r in with_att if not r["note_in_sibling"]]
    print(f"  첨부 '주석' 절 글자 합계 {sum(a['note_chars'] for r in borrow for a in r['attachments']):,}자 "
          f"(실제로 빌려 자르는 {len(borrow)}개 보고서, 임베딩이 드는 양)\n")
    for r in recs:
        print(f"{r['rcept_no']}  {r['corp_name'] or '?'}  {r['report_nm'] or '?'}  본문 주석 {r['main_note_chars']:,}자")
        for v in r["other_versions"]:
            mark = "주석" if v["rcept_no"] == r["note_in_sibling"] or v["main_note_chars"] >= threshold else "  - "
            print(f"    [{mark}] 다른 판 {v['rcept_no']}  본문 주석 {v['main_note_chars']:,}자")
        if not r["attachments"]:
            print("    첨부 없음")
        for a in r["attachments"]:
            mark = "주석" if a["note_chars"] else "  - "
            titles = ", ".join(a["note_titles"]) if a["note_titles"] else "-"
            print(f"    [{mark}] {a['file_name']}  {a['doc_kind_name'] or '?'}  주석 절 {a['note_sections']}개 {a['note_chars']:,}자  제목: {titles}")


def print_chunks(con: duckdb.DuckDBPyConnection, rcept_no: str, strategy: str, section_part: str | None, limit: int) -> None:
    sql = "SELECT seq, kind, path, char_count, text FROM chunk WHERE rcept_no = ? AND strategy = ?"
    params: list = [rcept_no, strategy]
    if section_part:
        sql += " AND contains(path, ?)"
        params.append(section_part)
    rows = con.execute(sql + " ORDER BY seq LIMIT ?", params + [limit]).fetchall()
    if not rows:
        print("조각이 없습니다 (전략·접수번호·섹션 글자를 확인하세요)")
    for seq, kind, path, n, text in rows:
        print(f"\n=== #{seq} [{kind}] {path}  ({n}자)")
        print(text[:1200] + (" …" if len(text) > 1200 else ""))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="document_section → chunk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--strategy", default="section", help="fixed / section / section_path / all")
    b.add_argument("--rcept", nargs="*", help="접수번호들")
    b.add_argument("--from-eval", action="store_true", help="평가 세트 근거 보고서만")
    b.add_argument("--kind", help="정기보고서 코드 (11011 사업보고서, 11012 반기, 11013 1분기, 11014 3분기). 파싱된 것 중 그 종류 전부")
    b.add_argument("--attachments", action="store_true", help="첨부 파일도 자른다 (기본은 본문만)")
    b.add_argument("--max-chars", type=int, default=MAX_CHARS)
    sub.add_parser("stats")
    g = sub.add_parser("note-gap", help="본문 주석이 비어 있는 보고서와 그 첨부의 '주석' 절 (읽기만)")
    g.add_argument("--threshold", type=int, default=NOTE_GAP_THRESHOLD, help="본문 주석 글자 수 기준 (미만이면 비어 있다고 봄)")
    s = sub.add_parser("show")
    s.add_argument("rcept_no")
    s.add_argument("--strategy", default="section")
    s.add_argument("--section", help="섹션 경로에 든 글자")
    s.add_argument("--limit", type=int, default=5)
    args = ap.parse_args(argv)

    if args.cmd == "build":
        strategies = list(STRATEGIES) if args.strategy == "all" else [args.strategy]
        with connect() as con:
            if args.rcept:
                rcept_nos = args.rcept
            elif args.from_eval:
                rcept_nos = eval_rcept_nos()
            else:
                rcept_nos = parsed_rcept_nos(con, args.kind)
            print(f"대상 보고서 {len(rcept_nos)}개, 전략 {strategies}, 한도 {args.max_chars}자")
            stats = build_chunks(con, rcept_nos, strategies, args.attachments, args.max_chars)
        print(stats)
        if stats["note_fallback"]:
            print(f"본문 주석이 없어 첨부 감사보고서의 주석 절을 함께 자른 보고서 {len(stats['note_fallback'])}개: "
                  + ", ".join(stats["note_fallback"][:5]))
        if stats["note_in_sibling"]:
            print(f"본문 주석은 없지만 같은 보고서의 다른 판 본문에 있어 첨부를 빌리지 않은 보고서 {len(stats['note_in_sibling'])}개: "
                  + ", ".join(f"{k}→{v}" for k, v in list(stats["note_in_sibling"].items())[:5]))
        if stats["no_sections"]:
            print(f"파싱된 섹션이 없는 접수번호 {len(stats['no_sections'])}개 (먼저 python -m src.loaders.documents parse): "
                  + ", ".join(stats["no_sections"][:5]))
        return 0
    with connect(read_only=True) as con:
        if args.cmd == "stats":
            print_stats(con)
        elif args.cmd == "note-gap":
            print_note_gap(con, args.threshold)
        else:
            print_chunks(con, args.rcept_no, args.strategy, args.section, args.limit)
    return 0


if __name__ == "__main__":
    sys.exit(main())
