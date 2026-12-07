"""chunks.note_gap — 본문 주석이 비어 있는 보고서와 첨부의 '주석' 절을 찾는 진단 (DuckDB 메모리, 실제 schema.sql)."""

import json
import unittest

import duckdb

from src.loaders.chunks import note_gap
from src.loaders.duckdb_store import SCHEMA_PATH


def _section(con, rcept_no, file_name, section_id, depth, title, path, is_note, chars, kind_name=None):
    con.execute(
        """INSERT INTO document_section (rcept_no, file_name, doc_kind, doc_kind_name, section_id, parent_section_id, depth, atoc_id, aid,
               assoc_note, title, path, is_note, explicit_section, text, tables, char_count, table_count)
           VALUES (?, ?, NULL, ?, ?, NULL, ?, NULL, NULL, NULL, ?, ?, ?, true, ?, ?, ?, 0)""",
        [rcept_no, file_name, kind_name, section_id, depth, title, path, is_note, "가" * chars, json.dumps([]), chars],
    )


class NoteGapTest(unittest.TestCase):
    def setUp(self):
        self.con = duckdb.connect()
        self.con.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.con.execute("INSERT INTO disclosure (rcept_no, corp_code, corp_name, report_nm, rcept_dt, loaded_at) VALUES "
                         "('A', '1', '케이비캐피탈', '사업보고서 (2025.12)', DATE '2026-03-13', now()), "
                         "('B', '2', '국민은행', '사업보고서 (2025.12)', DATE '2026-03-13', now())")
        # A: 본문 주석 0자, 첨부 감사보고서에만 '주석' 절
        _section(self.con, "A", "A.xml", 1, 1, "III. 재무에 관한 사항", "III. 재무에 관한 사항", False, 500, "사업보고서")
        _section(self.con, "A", "A.xml", 2, 2, "3. 연결재무제표 주석", "III. 재무에 관한 사항 > 3. 연결재무제표 주석", True, 0, "사업보고서")
        _section(self.con, "A", "A_00760.xml", 1, 1, "독립된 감사인의 감사보고서", "독립된 감사인의 감사보고서", False, 3000, "감사보고서")
        _section(self.con, "A", "A_00760.xml", 2, 1, "주석", "주석", False, 100, "감사보고서")
        _section(self.con, "A", "A_00760.xml", 3, 2, "1. 회사의 개요", "주석 > 1. 회사의 개요", False, 2000, "감사보고서")
        _section(self.con, "A", "A_00761.xml", 1, 1, "내부회계관리제도 운영실태보고서", "내부회계관리제도 운영실태보고서", False, 800, "내부회계관리제도")
        # B: 본문에 주석이 있다 → 나오지 않아야 함
        _section(self.con, "B", "B.xml", 1, 2, "3. 연결재무제표 주석", "III. 재무에 관한 사항 > 3. 연결재무제표 주석", True, 50000, "사업보고서")
        _section(self.con, "B", "B_00760.xml", 1, 1, "주석", "주석", False, 50000, "감사보고서")

    def test_only_reports_with_empty_main_note(self):
        recs = note_gap(self.con, threshold=1000)
        self.assertEqual([r["rcept_no"] for r in recs], ["A"])
        a = recs[0]
        self.assertEqual(a["corp_name"], "케이비캐피탈")
        self.assertEqual(a["main_note_chars"], 0)
        by_file = {x["file_name"]: x for x in a["attachments"]}
        self.assertEqual(set(by_file), {"A_00760.xml", "A_00761.xml"})
        audit = by_file["A_00760.xml"]
        self.assertEqual(audit["note_chars"], 2100)      # '주석' 절(100) + 그 아래 절(2000). 감사보고서 본문 3000은 제외
        self.assertEqual(audit["note_sections"], 2)
        self.assertEqual(audit["note_titles"], ["주석"])
        self.assertEqual(by_file["A_00761.xml"]["note_chars"], 0)

    def test_other_version_with_notes_is_reported(self):
        # A의 정정본 C: 본문에 주석이 있다 → A 줄에 other_versions·note_in_sibling으로 나온다(A는 여전히 "본문 주석 없음"으로 세어진다). B는 다른 회사라 무관
        self.con.execute("INSERT INTO disclosure (rcept_no, corp_code, corp_name, report_nm, rcept_dt, loaded_at) VALUES "
                         "('C', '1', '케이비캐피탈', '[기재정정]사업보고서 (2025.12)', DATE '2026-03-31', now())")
        recs = note_gap(self.con, threshold=1000)
        self.assertEqual(recs[0]["other_versions"], [])            # C는 아직 파싱 전
        self.assertIsNone(recs[0]["note_in_sibling"])
        _section(self.con, "C", "C.xml", 1, 2, "5. 재무제표 주석", "III. 재무에 관한 사항 > 5. 재무제표 주석", True, 40000, "사업보고서")
        recs = note_gap(self.con, threshold=1000)
        self.assertEqual([r["rcept_no"] for r in recs], ["A"])
        self.assertEqual(recs[0]["other_versions"], [{"rcept_no": "C", "main_note_chars": 40000}])
        self.assertEqual(recs[0]["note_in_sibling"], "C")

    def test_threshold(self):
        # 기준을 낮추면 A도 빠진다 (0자 < 0은 거짓)
        self.assertEqual(note_gap(self.con, threshold=0), [])


if __name__ == "__main__":
    unittest.main()
