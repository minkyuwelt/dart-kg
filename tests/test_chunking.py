"""Phase 3 청킹 테스트 (0008 초안). DART API·임베딩 모델 없이 작은 섹션으로 확인한다.

확인하는 것
1) pack: 문단을 한도 안팎으로 묶고, 긴 문단은 문장 끝에서 자르고, 겹침은 앞 묶음 마지막 문단 하나
2) 표 → 문장: 머리행 여러 줄을 열 이름으로 합치고 "열이름: 값", 병합 복제 칸은 한 번만, 머리행 없는 표는 값만
3) 전략: section은 섹션 울타리·표 따로, section_path는 embed_text에만 꼬리표, fixed는 섹션 무시 고정 길이
4) DB: build_chunks 멱등(두 번 돌려도 수 같음), 본문 파일만/첨부 포함, --from-eval 접수번호, stats
5) 본문 주석이 없는 보고서는 첨부 감사보고서의 주석(is_note) 절만 함께 자른다 (note_fallback). 본문에 주석이 있으면 첨부는 안 자른다
   판정은 보고서 묶음(원본+정정본, report_family) 단위 — 정정본 본문에 주석이 있으면 원본도 첨부를 빌리지 않는다 (note_in_sibling)
5) 검색: chunk:<전략> 검색기가 평가 지표에 그대로 들어간다
"""

import json
import unittest
from pathlib import Path

from eval.metrics import hit_at_k
from src.rag.retrievers import make_retriever
from src.loaders.chunking import DocMeta, SectionData, chunk_sections, pack, split_long, table_header_names, table_to_lines
from src.loaders.chunks import build_chunks, chunk_stats, eval_rcept_nos, files_of, note_fallback_files, note_sibling, parsed_rcept_nos, report_family
from src.loaders.duckdb_store import connect, upsert_disclosures
from tests.helpers import TempDuckDBTestCase

META = DocMeta("20260313000815", "20260313000815.xml", "00254045", "우리은행", "사업보고서 (2025.12)")
EXEC_TABLE = {"caption": None, "unit": None, "header_rows": 2,
              "rows": [["성명", "성별", "소유주식수", "소유주식수"], ["성명", "성별", "의결권 있는 주식", "의결권 없는 주식"],
                       ["정진완", "남", "-", "-"], ["양현근", "남", "100", "-"]]}


class PackTest(unittest.TestCase):
    def test_short_paragraphs_packed_up_to_limit_with_one_paragraph_overlap(self):
        paras = ["가" * 300, "나" * 300, "다" * 300, "라" * 300]
        groups = pack(paras, 1000, overlap=1)
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], "\n".join(["가" * 300, "나" * 300, "다" * 300]))
        self.assertEqual(groups[1], "\n".join(["다" * 300, "라" * 300]))  # 앞 묶음 마지막 문단을 겹침

    def test_long_paragraph_is_not_overlapped_and_no_group_made_of_overlap_only(self):
        # 600자 문단은 한도의 1/3(333자)보다 길어 겹치지 않는다. 겹쳤다면 둘째 조각이 1,200자가 됐을 것
        self.assertEqual(pack(["가" * 600, "나" * 600], 1000, overlap=1), ["가" * 600, "나" * 600])
        self.assertEqual(pack(["가" * 300, "나" * 300, "다" * 300, "라" * 100, "마" * 50], 1000, overlap=1)[1], "\n".join(["다" * 300, "라" * 100, "마" * 50]))

    def test_long_paragraph_split_at_sentence_end(self):
        text = "첫 문장입니다. " * 50 + "마지막 문장입니다."
        parts = split_long(text.strip(), 200)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 200 for p in parts))
        self.assertTrue(all(p.endswith("입니다.") for p in parts))
        self.assertEqual(split_long("짧다", 200), ["짧다"])
        self.assertEqual(split_long("가" * 450, 200), ["가" * 200, "가" * 200, "가" * 50])  # 문장 끝 없음 → 그냥 자름


class TableToLinesTest(unittest.TestCase):
    def test_multi_row_header_becomes_column_names_and_rows_become_sentences(self):
        self.assertEqual(table_header_names(EXEC_TABLE), ["성명", "성별", "소유주식수 의결권 있는 주식", "소유주식수 의결권 없는 주식"])
        head, lines = table_to_lines(EXEC_TABLE)
        self.assertEqual(head, "[표]")
        self.assertEqual(lines[0], "성명: 정진완 | 성별: 남 | 소유주식수 의결권 있는 주식: -")  # 옆 칸과 같은 "-"는 한 번
        self.assertEqual(lines[1], "성명: 양현근 | 성별: 남 | 소유주식수 의결권 있는 주식: 100 | 소유주식수 의결권 없는 주식: -")

    def test_caption_unit_and_headerless_table(self):
        t = {"caption": "2025.12.31", "unit": "(단위 : 백만원)", "header_rows": 0, "rows": [["자산총계", "27,394,372"], ["", ""]]}
        head, lines = table_to_lines(t)
        self.assertEqual(head, "[표] 2025.12.31 (단위 : 백만원)")
        self.assertEqual(lines, ["자산총계 | 27,394,372"])  # 빈 행은 뺌


class PackTablesTest(unittest.TestCase):
    def test_small_tables_in_one_section_share_a_chunk_and_big_table_splits_by_rows(self):
        from src.loaders.chunking import pack_tables
        small = {"caption": "2025.12.31", "unit": None, "header_rows": 0, "rows": [["(기준일 :", "2025.12.31", ")"]]}
        big = {"caption": None, "unit": None, "header_rows": 1,
               "rows": [["이름", "설명"]] + [[f"회사{i}", "설명" * 60] for i in range(12)]}  # 행마다 약 130자 → 1,000자 안에 7행
        out = pack_tables([small, small, EXEC_TABLE, big, small], 1000)
        # 작은 표 셋(기준일·기준일·임원)은 한 조각, 큰 표는 행 묶음 둘, 마지막 작은 표는 큰 표 둘째 묶음 뒤에 붙음
        self.assertEqual([ti for ti, _ in out], [0, 3, 3])
        first = out[0][1]
        self.assertEqual(first.count("[표]"), 3)
        self.assertIn("성명: 정진완", first)
        self.assertTrue(out[1][1].startswith("[표]\n이름: 회사0"))
        self.assertTrue(out[2][1].startswith("[표]\n이름: 회사"))      # 둘째 묶음도 머리를 다시 붙임
        self.assertIn("(기준일 : | 2025.12.31 | )", out[2][1])          # 마지막 작은 표가 함께
        self.assertTrue(all(len(text) <= 1000 for _, text in out))
        self.assertEqual(pack_tables([{"caption": None, "unit": None, "header_rows": 1, "rows": [["a", "b"]]}], 1000), [])  # 데이터 행 없음


class StrategyTest(unittest.TestCase):
    def sections(self):
        return [
            SectionData(1, "VII. 주주에 관한 사항", "VII. 주주에 관한 사항", False, "최대주주는 우리금융지주입니다.\n" + "설명. " * 300, []),
            SectionData(2, "VIII. 임원 > 1. 임원 현황", "1. 임원 현황", False, "가. 임원 현황", [EXEC_TABLE]),
            SectionData(3, "III. 재무 > 3. 연결재무제표 주석 > 1. 개요", "1. 개요", True, "주석 글.", []),
        ]

    def test_section_strategy_keeps_section_boundary_and_separates_tables(self):
        chunks = chunk_sections(META, self.sections(), "section", max_chars=1000)
        kinds = [(c.section_id, c.kind) for c in chunks]
        self.assertEqual(kinds[:2], [(1, "text"), (1, "text")])          # 섹션 1은 길어서 둘로
        self.assertIn((2, "text"), kinds); self.assertIn((2, "table"), kinds)
        self.assertEqual(kinds[-1], (3, "text"))
        self.assertTrue(all(c.section_id == 1 or c.char_count <= 1000 for c in chunks))
        table = next(c for c in chunks if c.kind == "table")
        self.assertTrue(table.text.startswith("[표]\n성명: 정진완"))
        self.assertEqual(table.table_index, 0)
        self.assertEqual([c.seq for c in chunks], list(range(len(chunks))))
        self.assertEqual(chunks[0].embed_text, chunks[0].text)          # section은 꼬리표 없음
        self.assertTrue(chunks[-1].is_note)

    def test_section_path_strategy_prefixes_embed_text_only(self):
        chunks = chunk_sections(META, self.sections(), "section_path")
        c = chunks[0]
        self.assertEqual(c.embed_text, "우리은행 | 사업보고서 (2025.12) | VII. 주주에 관한 사항\n" + c.text)
        self.assertFalse(c.text.startswith("우리은행 |"))
        self.assertNotEqual(c.text_hash(), chunk_sections(META, self.sections(), "section")[0].text_hash())

    def test_fixed_strategy_ignores_sections(self):
        chunks = chunk_sections(META, self.sections(), "fixed", max_chars=500)
        self.assertTrue(all(c.char_count <= 500 for c in chunks))
        self.assertTrue(all(c.kind == "text" for c in chunks))
        joined = "\n".join(c.text for c in chunks)
        self.assertIn("성명: 정진완", joined)                           # 표도 문장으로 섞여 들어감
        self.assertEqual(chunks[0].section_id, 1)
        # 섹션 경계를 무시하므로 임원 표와 주석 글이 한 조각에 섞인다. 조각의 섹션은 시작 위치의 섹션
        mixed = next(c for c in chunks if "성명: 정진완" in c.text)
        self.assertIn("주석 글.", mixed.text)
        self.assertEqual([c.section_id for c in chunks], sorted(c.section_id for c in chunks))

    def test_unknown_strategy(self):
        with self.assertRaises(ValueError):
            chunk_sections(META, [], "semantic")


class BuildChunksTest(TempDuckDBTestCase):
    RCEPT = "20260313000815"

    def setUp(self):
        super().setUp()
        self.con = connect()
        self.addCleanup(self.con.close)
        upsert_disclosures(self.con, [{"rcept_no": self.RCEPT, "corp_code": "00254045", "corp_name": "우리은행", "stock_code": "",
                                       "corp_cls": "N", "report_nm": "사업보고서 (2025.12)", "flr_nm": "우리은행", "rcept_dt": "20260313", "rm": ""}])
        self._insert(self.RCEPT + ".xml", 1, "VII. 주주에 관한 사항", "최대주주는 우리금융지주이며 지분율은 100%입니다.", [])
        self._insert(self.RCEPT + ".xml", 2, "VIII. 임원 > 1. 임원 현황", "가. 임원 현황", [EXEC_TABLE])
        self._insert(self.RCEPT + "_00760.xml", 1, "감사보고서", "감사 의견은 적정입니다.", [])

    def _insert(self, file_name, section_id, path, text, tables, is_note=False, kind_name="사업보고서", rcept_no=None):
        title = path.split(" > ")[-1]
        self.con.execute(
            "INSERT INTO document_section VALUES (?, ?, '11011', ?, ?, NULL, 1, NULL, NULL, NULL, ?, ?, ?, true, ?, ?, ?, ?)",
            [rcept_no or self.RCEPT, file_name, kind_name, section_id, title, path, is_note, text, json.dumps(tables, ensure_ascii=False),
             len(text), len(tables)],
        )

    def _insert_attachment_notes(self, rcept_no, file_name, kind_name="연결감사보고서"):
        base = "(첨부)연 결 재 무 제 표 > 주석"
        self._insert(file_name, 2, "독립된 감사인의 감사보고서", "감사 의견은 적정입니다.", [], kind_name=kind_name, rcept_no=rcept_no)
        self._insert(file_name, 3, base + " > ·1. 일반사항", "지배회사는 여신전문금융업을 영위합니다.", [], is_note=True, kind_name=kind_name, rcept_no=rcept_no)
        self._insert(file_name, 4, base + " > ·2. 중요한 회계정책", "연결재무제표는 한국채택국제회계기준에 따라 작성되었습니다.", [], is_note=True,
                     kind_name=kind_name, rcept_no=rcept_no)

    def test_build_is_idempotent_and_main_file_only_by_default(self):
        stats = build_chunks(self.con, [self.RCEPT], ["section", "section_path"])
        self.assertEqual(stats["files"], 1)
        self.assertEqual(stats["chunks"]["section"], 3)                 # 글 2 + 표 1
        self.assertEqual(stats["chunks"]["section"], stats["chunks"]["section_path"])
        again = build_chunks(self.con, [self.RCEPT], ["section"])
        self.assertEqual(again["chunks"]["section"], 3)
        n = self.con.execute("SELECT count(*) FROM chunk").fetchone()[0]
        self.assertEqual(n, 6)
        row = self.con.execute("SELECT chunk_id, corp_name, report_nm, kind FROM chunk WHERE strategy='section' ORDER BY seq").fetchall()
        self.assertEqual(row[0], (f"section:{self.RCEPT}:{self.RCEPT}.xml:0", "우리은행", "사업보고서 (2025.12)", "text"))
        self.assertEqual(row[2][3], "table")

    def test_attachments_and_missing_sections(self):
        stats = build_chunks(self.con, [self.RCEPT, "20990101000001"], ["fixed"], attachments=True)
        self.assertEqual(stats["files"], 2)
        self.assertEqual(stats["no_sections"], ["20990101000001"])
        self.assertEqual(stats["note_fallback"], [])
        self.assertEqual(self.con.execute("SELECT count(DISTINCT file_name) FROM chunk").fetchone()[0], 2)

    def test_main_without_notes_borrows_attachment_note_sections_only(self):
        # 케이비캐피탈 2025.12 모양: 본문에 주석 0자, 첨부 연결감사보고서에 주석. --attachments 없이도 첨부의 주석 절만 함께 자른다
        kb = "20260313001068"
        upsert_disclosures(self.con, [{"rcept_no": kb, "corp_code": "00111111", "corp_name": "케이비캐피탈", "stock_code": "", "corp_cls": "N",
                                       "report_nm": "사업보고서 (2025.12)", "flr_nm": "케이비캐피탈", "rcept_dt": "20260313", "rm": ""}])
        self._insert(kb + ".xml", 1, "I. 회사의 개요", "케이비캐피탈은 여신전문금융회사입니다.", [], rcept_no=kb)
        self._insert_attachment_notes(kb, kb + "_00761.xml")
        self._insert(kb + "_00762.xml", 1, "내부회계관리제도 감사보고서", "내부회계 의견.", [], kind_name="내부회계관리제도감사보고서", rcept_no=kb)
        self.assertEqual(note_fallback_files(self.con, kb), [kb + "_00761.xml"])            # 주석이 있는 감사보고서만, 내부회계 첨부는 아님
        self.assertEqual(files_of(self.con, kb, attachments=False), [(kb + ".xml", False), (kb + "_00761.xml", True)])
        stats = build_chunks(self.con, [kb], ["section_path"])
        self.assertEqual((stats["files"], stats["note_fallback"]), (2, [kb]))
        rows = self.con.execute("SELECT file_name, path, is_note FROM chunk WHERE rcept_no = ? ORDER BY file_name, seq", [kb]).fetchall()
        self.assertEqual(rows, [(kb + ".xml", "I. 회사의 개요", False),
                                (kb + "_00761.xml", "(첨부)연 결 재 무 제 표 > 주석 > ·1. 일반사항", True),
                                (kb + "_00761.xml", "(첨부)연 결 재 무 제 표 > 주석 > ·2. 중요한 회계정책", True)])  # 감사의견 절은 안 들어감
        self.assertTrue(rows[1][1] in self.con.execute(
            "SELECT embed_text FROM chunk WHERE chunk_id = ?", [f"section_path:{kb}:{kb}_00761.xml:0"]).fetchone()[0])
        again = build_chunks(self.con, [kb], ["section_path"])                            # 멱등
        self.assertEqual(again["chunks"]["section_path"], 3)
        self.assertEqual(self.con.execute("SELECT count(*) FROM chunk WHERE rcept_no = ?", [kb]).fetchone()[0], 3)

    def test_sibling_version_with_notes_stops_borrowing(self):
        # 케이비캐피탈 실제 모양(0010 12차): 원본 3/13(1068)은 본문 주석 0자·첨부에만, 3/31 [기재정정](4951)은 본문에 주석.
        # 검색기가 최신 판을 앞세우므로 원본에 첨부를 빌려 넣으면 겹침만 생긴다 → 묶음 안 어느 판 본문에라도 주석이 있으면 빌리지 않는다
        kb, fix = "20260313001068", "20260331004951"
        other = "20260313009999"  # 다른 회사의 같은 이름 보고서 — 묶음에 들어가면 안 된다
        upsert_disclosures(self.con, [
            {"rcept_no": kb, "corp_code": "00111111", "corp_name": "케이비캐피탈", "stock_code": "", "corp_cls": "N",
             "report_nm": "사업보고서 (2025.12)", "flr_nm": "케이비캐피탈", "rcept_dt": "20260313", "rm": ""},
            {"rcept_no": fix, "corp_code": "00111111", "corp_name": "케이비캐피탈", "stock_code": "", "corp_cls": "N",
             "report_nm": "[기재정정]사업보고서 (2025.12)", "flr_nm": "케이비캐피탈", "rcept_dt": "20260331", "rm": "정"},
            {"rcept_no": other, "corp_code": "00222222", "corp_name": "다른회사", "stock_code": "", "corp_cls": "N",
             "report_nm": "사업보고서 (2025.12)", "flr_nm": "다른회사", "rcept_dt": "20260313", "rm": ""}])
        self._insert(kb + ".xml", 1, "I. 회사의 개요", "케이비캐피탈은 여신전문금융회사입니다.", [], rcept_no=kb)
        self._insert_attachment_notes(kb, kb + "_00761.xml")
        self._insert(other + ".xml", 3, "III. 재무에 관한 사항 > 3. 연결재무제표 주석 > 1. 일반사항", "다른 회사 주석. " * 300, [], is_note=True, rcept_no=other)
        self.assertEqual(report_family(self.con, kb), [kb, fix])
        self.assertEqual(report_family(self.con, "20990101000001"), ["20990101000001"])     # disclosure에 없으면 자기 자신만
        # 정정본이 아직 파싱되지 않았으면(본문 주석을 모름) 원본은 종전대로 첨부를 빌린다
        self.assertEqual(note_fallback_files(self.con, kb), [kb + "_00761.xml"])
        self.assertIsNone(note_sibling(self.con, kb))
        # 정정본 본문에 주석이 들어오면 원본은 빌리지 않는다
        self._insert(fix + ".xml", 3, "III. 재무에 관한 사항 > 5. 재무제표 주석 > 1. 일반사항", "주석 글. " * 300, [], is_note=True, rcept_no=fix)
        self.assertEqual(note_fallback_files(self.con, kb), [])
        self.assertEqual(note_sibling(self.con, kb), fix)
        self.assertIsNone(note_sibling(self.con, fix))                                      # 자기 본문에 있으면 None
        self.assertEqual(files_of(self.con, kb, attachments=False), [(kb + ".xml", False)])
        stats = build_chunks(self.con, [kb, fix], ["section_path"])
        self.assertEqual((stats["files"], stats["note_fallback"], stats["note_in_sibling"]), (2, [], {kb: fix}))
        self.assertEqual(self.con.execute("SELECT count(*) FROM chunk WHERE rcept_no = ?", [kb]).fetchone()[0], 1)  # 본문 조각만
        # 정정본 본문 주석이 기준 미만이면 다시 빌린다 (threshold 인자)
        self.assertEqual(note_fallback_files(self.con, kb, threshold=10_000), [kb + "_00761.xml"])

    def test_main_with_notes_does_not_borrow_attachment(self):
        # 본문에 주석이 충분히 있으면(1,000자 이상) 첨부 감사보고서의 주석은 본문과 겹치므로 자르지 않는다
        self._insert(self.RCEPT + ".xml", 3, "III. 재무에 관한 사항 > 3. 연결재무제표 주석 > 1. 일반사항", "주석 글. " * 300, [], is_note=True)
        self._insert_attachment_notes(self.RCEPT, self.RCEPT + "_00761.xml")
        self.assertEqual(note_fallback_files(self.con, self.RCEPT), [])
        stats = build_chunks(self.con, [self.RCEPT], ["section"])
        self.assertEqual((stats["files"], stats["note_fallback"]), (1, []))
        self.assertEqual(self.con.execute("SELECT count(DISTINCT file_name) FROM chunk").fetchone()[0], 1)

    def test_stats_and_eval_and_parsed_rcept_nos(self):
        build_chunks(self.con, [self.RCEPT], ["section"])
        st = chunk_stats(self.con)
        self.assertEqual((st[0]["strategy"], st[0]["chunks"], st[0]["documents"], st[0]["tables"]), ("section", 3, 1, 1))
        q = Path(self.tmp.name) / "q.jsonl"
        q.write_text(json.dumps({"id": "d1", "question": "q", "type": "정형표", "phase": 3, "status": "ready", "answer": "a",
                                 "evidence_rcept_no": [self.RCEPT, "20250318001159"], "evidence_section": None, "source": "t", "note": ""},
                                ensure_ascii=False) + "\n" +
                     json.dumps({"id": "d2", "question": "q", "type": "정형표", "phase": 3, "status": "draft", "answer": "",
                                 "evidence_rcept_no": ["20200101000001"], "evidence_section": None, "source": "t", "note": ""},
                                ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertEqual(eval_rcept_nos(q), ["20250318001159", self.RCEPT])  # draft 제외, 정렬
        self.assertEqual(parsed_rcept_nos(self.con, "11011"), [self.RCEPT])
        self.assertEqual(parsed_rcept_nos(self.con, "11013"), [])

    def test_chunk_retriever_scores_path_and_body(self):
        build_chunks(self.con, [self.RCEPT], ["section", "section_path"])
        r = make_retriever("chunk:section", self.con)
        hits = r.search("2025년 말 기준 우리은행의 최대주주는 누구인가?", 5)
        self.assertEqual(r.name, "chunk-section")
        self.assertEqual(hits[0].path, "VII. 주주에 관한 사항")
        self.assertEqual(hit_at_k(hits, [self.RCEPT], 5, "VII. 주주에 관한 사항"), 1)
        # section_path는 꼬리표(회사명·보고서)가 embed_text에 있어 회사명 낱말로도 점수를 얻는다
        r2 = make_retriever("chunk:section_path", self.con)
        self.assertTrue(all(h.score >= 1 for h in r2.search("우리은행 감사", 5)))
        with self.assertRaises(SystemExit):
            make_retriever("chunk:semantic", self.con)


if __name__ == "__main__":
    unittest.main()
