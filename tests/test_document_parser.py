"""Phase 3 원문 파서 테스트. 실제 DART XML(dart4.xsd) 구조를 본뜬 작은 XML로 확인한다 (개인정보 없음, API 없음).

확인하는 것
1) SECTION-n 중첩 → 깊이·경로·부모. 섹션 태그 없는 TITLE ATOC="Y"는 하위 섹션으로
2) 문단: 서식 태그 벗김, 공백 정리, 빈 문단 제외. 소제목(ATOC="N")은 문단이자 표 캡션
3) 표: THEAD 행 수, TE 글자, TR 밖 TU는 단위·TR 안 TU는 칸, COLSPAN/ROWSPAN 값 복제
4) 주석 섹션 표시, 첨부 파일의 문서 종류
5) rebuild_sections: ZIP 전체 재생성, 어느 파서 단계로 성공했는지 기록, 다시 돌려도 행 수 같음
6) 파서 3단계 (0007): 정상 → etree, 그대로의 `<`·`&` → etree+escape(글자 보존), 닫히지 않은 태그 → lxml
"""

import unittest
from pathlib import Path

from src.loaders.document_parser import Table, escape_stray, explain_failure, is_prose_table, normalize_encoding, parse_document_xml, parse_table, parse_tree, split_fused_heading
from src.loaders.documents import raw_context, rebuild_sections, save_document, why_lxml
from src.loaders.duckdb_store import connect
from tests.test_documents import make_zip
from tests.helpers import TempDuckDBTestCase

MAIN_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="dart4.xsd">
<DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME>
<COMPANY-NAME AREGCIK="00688996">주식회사 KB금융지주</COMPANY-NAME>
<SUMMARY><EXTRACTION ACODE="IFRS_YN">Y</EXTRACTION></SUMMARY>
<BODY ATOCID="6">
<COVER>
<P USERMARK="F-18 ">   주식회사 KB금융지주</P>
<COVER-TITLE ATOC="Y" ATOCID="1">사 업 보 고 서</COVER-TITLE>
<P></P>
</COVER>
<SECTION-1 ACLASS="MANDATORY" AID="CEO-CERT">
<TITLE ATOC="Y" ATOCID="2">【 대표이사 등의 확인 】</TITLE>
<IMAGE><IMG WIDTH="1">확인.jpg</IMG><IMG-CAPTION ATOC="N">확인</IMG-CAPTION></IMAGE>
<PGBRK></PGBRK>
</SECTION-1>
<SECTION-1>
<TITLE ATOC="Y" ATOCID="3">I. 회사의 개요</TITLE>
<P></P>
<SECTION-2>
<TITLE ATOC="Y" AASSOCNOTE="D-0-1-1-0" ATOCID="4">1. 회사의 개요</TITLE>
<P>당사는   <SPAN ACLASS="BOLD">금융지주회사</SPAN>로서
 자회사를 지배합니다.</P>
<P>  </P>
<TITLE ATOC="N">주요 자회사</TITLE>
<TABLE-GROUP ACLASS="NORMAL">
<TU ALIGN="RIGHT">(단위 : 백만원)</TU>
<TABLE ACLASS="NORMAL" WIDTH="600">
<COLGROUP><COL WIDTH="200"/><COL WIDTH="200"/><COL WIDTH="200"/></COLGROUP>
<THEAD><TR ACOPY="Y"><TH ROWSPAN="2"><TE>회사명</TE></TH><TH COLSPAN="2"><TE>지분</TE></TH></TR>
<TR><TH><TE>주식수</TE></TH><TH><TE>지분율</TE></TH></TR></THEAD>
<TBODY>
<TR><TD><TE>KB국민은행</TE></TD><TD><TE>404,379,116</TE></TD><TD><TE>100.0</TE></TD></TR>
<TR><TD><TE>KB증권</TE></TD><TD><TE>298,620,424</TE></TD><TD><TE>100.0</TE></TD></TR>
</TBODY>
</TABLE>
</TABLE-GROUP>
</SECTION-2>
</SECTION-1>
<SECTION-1>
<TITLE ATOC="Y" ATOCID="10">III. 재무에 관한 사항</TITLE>
<SECTION-2>
<TITLE ATOC="Y" ATOCID="134">3. 연결재무제표 주석</TITLE>
<TITLE ATOC="Y" ATOCID="241">1. 지배기업의 개요 (연결)</TITLE>
<P>지배기업 설명.</P>
<TITLE ATOC="Y" ATOCID="242">2. 작성기준 (연결)</TITLE>
<P>작성기준 설명.</P>
</SECTION-2>
<SECTION-2>
<TITLE ATOC="Y" ATOCID="135">4. 별도재무제표</TITLE>
<P>별도 설명.</P>
</SECTION-2>
</SECTION-1>
</BODY>
</DOCUMENT>
"""

ATTACH_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT>
<DOCUMENT-NAME ACODE="00761">연결감사보고서</DOCUMENT-NAME>
<COMPANY-NAME AREGCIK="00688996">주식회사 KB금융지주</COMPANY-NAME>
<BODY>
<COVER><COVER-TITLE ATOC="Y" ATOCID="1">감 사 보 고 서</COVER-TITLE></COVER>
<SECTION-1><TITLE ATOC="Y" ATOCID="2">독립된 감사인의 감사보고서</TITLE><P>감사 의견.</P></SECTION-1>
<SECTION-1><TITLE ATOC="Y" ATOCID="3">(첨부)연 결 재 무 제 표</TITLE><P>연결재무상태표.</P>
<SECTION-2><TITLE ATOC="Y" ATOCID="4">주석</TITLE><P>제 1 기</P>
<SECTION-3><TITLE ATOC="Y" ATOCID="5">·1. 일반사항</TITLE><P>지배회사는 여신전문금융업을 영위합니다.</P></SECTION-3>
</SECTION-2></SECTION-1>
<SECTION-1><TITLE ATOC="Y" ATOCID="6">외부감사 실시내용</TITLE><P>감사시간.</P></SECTION-1>
</BODY>
</DOCUMENT>
"""

BROKEN_XML = '<?xml version="1.0" encoding="utf-8"?><DOCUMENT><BODY><P>닫히지 않음</BODY>'.encode("utf-8")


class ParseDocumentXmlTest(unittest.TestCase):
    def setUp(self):
        self.parsed = parse_document_xml("20260313001191.xml", MAIN_XML.encode("utf-8"))
        self.by_title = {s.title: s for s in self.parsed.sections}

    def test_document_metadata(self):
        self.assertEqual((self.parsed.doc_kind, self.parsed.doc_kind_name, self.parsed.company_name),
                         ("11011", "사업보고서", "주식회사 KB금융지주"))

    def test_sections_depth_path_parent(self):
        titles = [(s.depth, s.title, s.explicit) for s in self.parsed.sections]
        self.assertEqual(titles, [
            (0, "사 업 보 고 서", True),
            (1, "【 대표이사 등의 확인 】", True),
            (1, "I. 회사의 개요", True),
            (2, "1. 회사의 개요", True),
            (1, "III. 재무에 관한 사항", True),
            (2, "3. 연결재무제표 주석", True),
            (3, "1. 지배기업의 개요 (연결)", False),   # 섹션 태그 없는 제목 → 깊이 2+1
            (3, "2. 작성기준 (연결)", False),           # 같은 깊이의 앞 제목을 닫고 새로 열림
            (2, "4. 별도재무제표", True),
        ])
        overview = self.by_title["1. 회사의 개요"]
        self.assertEqual(overview.path, "I. 회사의 개요 > 1. 회사의 개요")
        self.assertEqual(overview.parent_section_id, self.by_title["I. 회사의 개요"].section_id)
        self.assertEqual((overview.atoc_id, overview.assoc_note), ("4", "D-0-1-1-0"))
        self.assertEqual(self.by_title["【 대표이사 등의 확인 】"].aid, "CEO-CERT")
        note = self.by_title["2. 작성기준 (연결)"]
        self.assertEqual(note.path, "III. 재무에 관한 사항 > 3. 연결재무제표 주석 > 2. 작성기준 (연결)")
        self.assertEqual(note.parent_section_id, self.by_title["3. 연결재무제표 주석"].section_id)
        self.assertEqual(note.paragraphs, ["작성기준 설명."])
        self.assertEqual(self.by_title["1. 지배기업의 개요 (연결)"].paragraphs, ["지배기업 설명."])

    def test_paragraph_cleaning_and_cover(self):
        overview = self.by_title["1. 회사의 개요"]
        self.assertEqual(overview.paragraphs, ["당사는 금융지주회사로서 자회사를 지배합니다.", "주요 자회사"])
        self.assertEqual(self.by_title["사 업 보 고 서"].paragraphs, ["주식회사 KB금융지주"])  # 표지 문단, 빈 P 제외
        self.assertEqual(self.by_title["【 대표이사 등의 확인 】"].paragraphs, [])  # 이미지만 있는 섹션

    def test_table_grid_header_unit_caption(self):
        [table] = self.by_title["1. 회사의 개요"].tables
        self.assertEqual(table.caption, "주요 자회사")
        self.assertEqual(table.unit, "(단위 : 백만원)")
        self.assertEqual(table.header_rows, 2)
        self.assertEqual(table.rows, [
            ["회사명", "지분", "지분"],          # COLSPAN 복제
            ["회사명", "주식수", "지분율"],      # ROWSPAN 복제
            ["KB국민은행", "404,379,116", "100.0"],
            ["KB증권", "298,620,424", "100.0"],
        ])

    def test_note_flag(self):
        self.assertTrue(self.by_title["1. 지배기업의 개요 (연결)"].is_note)
        self.assertTrue(self.by_title["3. 연결재무제표 주석"].is_note)
        self.assertFalse(self.by_title["4. 별도재무제표"].is_note)
        self.assertFalse(self.by_title["1. 회사의 개요"].is_note)

    def test_attachment_kind(self):
        att = parse_document_xml("20260313001191_00761.xml", ATTACH_XML.encode("utf-8"))
        self.assertEqual((att.doc_kind, att.doc_kind_name), ("00761", "연결감사보고서"))
        self.assertEqual([s.title for s in att.sections], ["감 사 보 고 서", "독립된 감사인의 감사보고서", "(첨부)연 결 재 무 제 표", "주석",
                                                           "·1. 일반사항", "외부감사 실시내용"])

    def test_attachment_note_under_spaced_financial_statements_is_note(self):
        # 케이비캐피탈 2025.12처럼 주석이 첨부 감사보고서에만 있는 보고서: "(첨부)연 결 재 무 제 표 > 주석 > ·1. …"을 주석으로 본다 (2026-12-07)
        att = parse_document_xml("20260313001068_00761.xml", ATTACH_XML.encode("utf-8"))
        by_title = {s.title: s for s in att.sections}
        self.assertEqual(by_title["·1. 일반사항"].path, "(첨부)연 결 재 무 제 표 > 주석 > ·1. 일반사항")
        self.assertTrue(by_title["주석"].is_note)
        self.assertTrue(by_title["·1. 일반사항"].is_note)
        self.assertFalse(by_title["(첨부)연 결 재 무 제 표"].is_note)       # 재무제표 본표는 주석이 아니다
        self.assertFalse(by_title["독립된 감사인의 감사보고서"].is_note)
        self.assertFalse(by_title["외부감사 실시내용"].is_note)

    def test_te_directly_under_tr_is_a_cell(self):
        # 주석 표: TD 없이 TR 바로 아래 TE. 3차까지 이 행들이 모두 빠졌다 (raw 81245번째 줄)
        table, _ = parse_tree(b"""<TABLE><THEAD><TR><TH><TE>A</TE></TH><TH><TE>B</TE></TH></TR></THEAD>
            <TBODY><TR><TE COLSPAN="2">X</TE></TR><TR><TE>1</TE><TE>2</TE></TR></TBODY></TABLE>""")
        self.assertEqual(parse_table(table, None, None).rows, [["A", "B"], ["X", "X"], ["1", "2"]])

    def test_tu_directly_under_tr_is_a_cell_not_a_unit(self):
        # 임원 변동 표 (raw 20260313000815 4057~4063번째 줄을 본뜸): 날짜·주총 종류 칸이 TU다. 4차까지 이 칸들이 빠져
        # 머리행 5칸·몸통행 3칸으로 열이 밀렸고, 표 단위 자리에 날짜가 들어갈 수 있었다
        table, _ = parse_tree("""<TABLE><TU>(단위 : 명)</TU>
            <THEAD><TR><TH>변동일자</TH><TH>주총종류</TH><TH>신규</TH><TH>재선임</TH><TH>해임</TH></TR></THEAD>
            <TBODY><TR><TU AUNIT="CHG_DT" AUNITVALUE="20240321">2024.03.21</TU><TU AUNIT="GM_TYPE" AUNITVALUE="1">정기주총</TU>
            <TE ACODE="NAPP_NM">사외이사 A</TE><TE ACODE="RAPP_NM">사외이사 B</TE><TE ACODE="DISM_NM">-</TE></TR></TBODY></TABLE>""".encode())
        parsed = parse_table(table, None, None)
        self.assertEqual(parsed.rows, [["변동일자", "주총종류", "신규", "재선임", "해임"],
                                       ["2024.03.21", "정기주총", "사외이사 A", "사외이사 B", "-"]])
        self.assertEqual(parsed.unit, "(단위 : 명)")
        # 단위 TU가 없고 칸 TU만 있으면 단위는 비어야 한다
        table2, _ = parse_tree(b"<TABLE><TR><TU>2024.03.21</TU><TE>x</TE></TR></TABLE>")
        self.assertIsNone(parse_table(table2, None, None).unit)

    def test_unknown_entity_cr_becomes_space_others_kept_as_text(self):
        self.assertEqual(escape_stray(b"<P>&cr;&cr;a&amp;b&nbsp;</P>"), b"<P>  a&amp;b&amp;nbsp;</P>")
        pf = parse_document_xml("d.xml", b'<DOCUMENT><BODY><P>x&cr;y &nbsp;</P></BODY></DOCUMENT>')
        self.assertEqual((pf.parser, pf.sections[0].paragraphs), ("etree+escape", ["x y &nbsp;"]))

    def test_rowspan_spanning_into_later_rows(self):
        table, _ = parse_tree(b"""<TABLE><TR><TD ROWSPAN="3"><TE>A</TE></TD><TD><TE>1</TE></TD></TR>
            <TR><TD><TE>2</TE></TD></TR><TR><TD><TE>3</TE></TD></TR></TABLE>""")
        self.assertEqual(parse_table(table, None, None).rows, [["A", "1"], ["A", "2"], ["A", "3"]])


LENIENT_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT><DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y" ATOCID="1">주석</TITLE>
<P><당기말></P>
<P>신용등급은 S&P 기준이며 비율은 < 10% 입니다. 기호 &amp;는 그대로.</P>
<P><NICE신용평가>-장기 신용등급</P>
<TABLE><TR><TD><TE>S&P</TE></TD><TD><TE>Fitch</TE></TD></TR></TABLE>
<TABLE><TR><TH COLSPAN="8" ENG="" KB Insurance Co., Ltd "">㈜KB라이프생명보험</TH></TR></TABLE>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y" ATOCID="2">3. 연결재무제표 주석</TITLE>
<TITLE ATOC="Y" ATOCID="241">1. 지배기업의 개요 (연결)</TITLE>
<TABLE ACLASS="NORMAL"><TBODY><TR><TD><P>지배기업은 2008년 설립되었습니다.</P><P>본점은 서울입니다.</P></TD></TR></TBODY></TABLE>
<TABLE><TR><TD><TE></TE></TD></TR></TABLE>
<TITLE ATOC="Y" ATOCID="242">3. 중요한 회계정책 (연결)</TITLE>
<TABLE><TBODY>
<TR><TD COLSPAN="3">다음은 연결재무제표 작성에 적용된 중요한 회계정책입니다. 이러한 정책은 일관되게 적용되었습니다.</TD></TR>
<TR><TD>―</TD><TD COLSPAN="2">수준 1 : 동일한 자산이나 부채에 대한 활성시장의 공시가격</TD></TR>
<TR><TD>―</TD><TD COLSPAN="2">수준 2 : 직접적으로 또는 간접적으로 관측 가능한 투입변수</TD></TR>
</TBODY></TABLE>
<TABLE><TBODY><TR><TD>자산총계</TD><TD>1,000</TD></TR><TR><TD>부채총계</TD><TD>800</TD></TR></TBODY></TABLE>
</SECTION-1></BODY></DOCUMENT>"""


class LenientParsingTest(unittest.TestCase):
    """2026-11-24 노트북 실측: 내장 파서만으로는 458개 중 436개 실패 (`<당기말>`, `S&P`). 0007의 3단계."""

    def test_escape_stray_keeps_valid_markup(self):
        self.assertEqual(escape_stray(b"<P>a &amp; b &#60; &#x3C; <!-- c --></P>"), b"<P>a &amp; b &#60; &#x3C; <!-- c --></P>")
        self.assertEqual(escape_stray("<P>S&P <당기말> < 10%</P>".encode("utf-8")),
                         "<P>S&amp;P &lt;당기말&gt; &lt; 10%</P>".encode("utf-8").replace(b"&gt;", b">"))

    def test_clean_file_uses_etree(self):
        self.assertEqual(parse_document_xml("a.xml", MAIN_XML.encode("utf-8")).parser, "etree")

    def test_attr_quotes_fixed_but_normal_attrs_untouched(self):
        self.assertEqual(escape_stray(b'<TH WIDTH="951" COLSPAN="8" ENG="" KB Insurance Co., Ltd "">x</TH>'),
                         b'<TH WIDTH="951" COLSPAN="8" ENG="&quot; KB Insurance Co., Ltd &quot;">x</TH>')
        self.assertEqual(escape_stray(b'<TITLE ATOC="Y" ATOCID="2" ENG="I. Company Overview">t</TITLE>'),
                         b'<TITLE ATOC="Y" ATOCID="2" ENG="I. Company Overview">t</TITLE>')

    def test_tag_like_korean_text_is_escaped_but_real_tags_kept(self):
        # `<NICE신용평가>` `<KB금융지주>`: 영문 뒤에 한글이 붙어 태그처럼 보이지만 글자 (why-lxml 22개)
        self.assertEqual(escape_stray("<P><NICE신용평가>-장기</P>".encode("utf-8")), "<P>&lt;NICE신용평가>-장기</P>".encode("utf-8"))
        # 이름 뒤 공백이 와도 속성 이름이 아니면 글자 (why-lxml 3차: `<upside 시나리오>`)
        self.assertEqual(escape_stray('<TD COLSPAN="7"><upside 시나리오></TD>'.encode("utf-8")), '<TD COLSPAN="7">&lt;upside 시나리오></TD>'.encode("utf-8"))
        self.assertEqual(escape_stray(b'<SECTION-1><TD COLSPAN="2"/><BR/>\n<P>\n</P></SECTION-1>'),
                         b'<SECTION-1><TD COLSPAN="2"/><BR/>\n<P>\n</P></SECTION-1>')
        pf = parse_document_xml("b.xml", LENIENT_XML.encode("utf-8"))
        self.assertEqual(pf.parser, "etree+escape")
        self.assertIn("<NICE신용평가>-장기 신용등급", pf.sections[0].paragraphs)

    def test_cp949_file_is_transcoded(self):
        # 2022년 이전 사업보고서: 선언은 utf-8인데 바이트는 EUC-KR (why-lxml 98개)
        raw = MAIN_XML.encode("cp949")
        data, changed = normalize_encoding(raw)
        self.assertTrue(changed)
        self.assertEqual(data, MAIN_XML.encode("utf-8"))
        self.assertEqual(normalize_encoding(MAIN_XML.encode("utf-8")), (MAIN_XML.encode("utf-8"), False))
        pf = parse_document_xml("a.xml", raw)
        self.assertEqual(pf.parser, "etree+cp949")
        self.assertEqual(pf.company_name, parse_document_xml("a.xml", MAIN_XML.encode("utf-8")).company_name)

    def test_prose_table_becomes_paragraphs_but_data_table_stays(self):
        pf = parse_document_xml("b.xml", LENIENT_XML.encode("utf-8"))
        [policy] = [s for s in pf.sections if s.title.startswith("3. 중요한 회계정책")]
        self.assertEqual(policy.paragraphs, [
            "다음은 연결재무제표 작성에 적용된 중요한 회계정책입니다. 이러한 정책은 일관되게 적용되었습니다.",
            "― 수준 1 : 동일한 자산이나 부채에 대한 활성시장의 공시가격",
            "― 수준 2 : 직접적으로 또는 간접적으로 관측 가능한 투입변수",
        ])
        self.assertEqual([t.rows for t in policy.tables], [[["자산총계", "1,000"], ["부채총계", "800"]]])  # 숫자 표는 표로
        self.assertFalse(is_prose_table(Table(None, None, 1, [["항목", "설명"], ["가", "긴 설명 " * 10]])))  # 머리행이 있으면 표

    def test_stray_lt_and_amp_parsed_with_text_preserved(self):
        pf = parse_document_xml("b.xml", LENIENT_XML.encode("utf-8"))
        self.assertEqual(pf.parser, "etree+escape")
        [section] = [s for s in pf.sections if s.title == "주석"]
        self.assertEqual(section.paragraphs, ["<당기말>", "신용등급은 S&P 기준이며 비율은 < 10% 입니다. 기호 &는 그대로.",
                                              "<NICE신용평가>-장기 신용등급", "㈜KB라이프생명보험"])  # 칸 하나짜리 표(속성 따옴표 깨진 것)는 문단으로
        self.assertEqual([t.rows for t in section.tables], [[["S&P", "Fitch"]]])

    def test_single_cell_table_is_text_box(self):
        # DART는 재무제표 주석 본문을 칸 하나짜리 표 안에 넣는다 → 표가 아니라 문단으로
        pf = parse_document_xml("b.xml", LENIENT_XML.encode("utf-8"))
        [note] = [s for s in pf.sections if s.title.startswith("1. 지배기업")]
        self.assertEqual(note.paragraphs, ["지배기업은 2008년 설립되었습니다.", "본점은 서울입니다."])
        self.assertEqual(note.tables, [])  # 빈 글상자도 표로 세지 않음
        self.assertTrue(note.is_note)

    def test_unclosed_tag_falls_back_to_lxml(self):
        pf = parse_document_xml("c.xml", BROKEN_XML)
        self.assertEqual(pf.parser, "lxml")
        self.assertEqual([p for s in pf.sections for p in s.paragraphs], ["닫히지 않음"])

    def test_raw_context_shows_lines_around_match(self):
        found = raw_context(MAIN_XML.encode("cp949"), "회사의 개요", around=1)
        self.assertEqual(len(found), 3)
        self.assertIn("회사의 개요", found[1][1])
        self.assertEqual(raw_context(b"<A/>", "none"), [])

    def test_explain_failure_points_at_offending_line(self):
        self.assertIsNone(explain_failure(LENIENT_XML.encode("utf-8")))  # 2단계로 되는 파일은 원인 없음
        kind, lineno, snippet = explain_failure(BROKEN_XML)
        self.assertEqual((kind, lineno), ("mismatched tag", 1))
        self.assertIn("</BODY>", snippet)


class RebuildSectionsTest(TempDuckDBTestCase):
    def extra_env(self):
        return {"DOCUMENTS_PATH": str(Path(self.tmp.name) / "docs")}

    def test_rebuild_writes_sections_and_records_failures_idempotently(self):
        good = make_zip({"20260313001191.xml": MAIN_XML.encode("utf-8"), "20260313001191_00761.xml": ATTACH_XML.encode("utf-8")})
        mixed = make_zip({"20250314000001.xml": ATTACH_XML.encode("utf-8"), "20250314000001_00001.xml": BROKEN_XML, "readme.txt": b"x"})
        with connect() as con:
            save_document(con, "20260313001191", good)
            save_document(con, "20250314000001", mixed)
            first = rebuild_sections(con)
            second = rebuild_sections(con)  # 다시 돌려도 같은 결과
            n_sections = con.execute("SELECT count(*) FROM document_section").fetchone()[0]
            parse_rows = con.execute("SELECT rcept_no, file_name, ok, doc_kind_name, section_count, table_count, parser FROM document_parse ORDER BY 1, 2").fetchall()
            note_count = con.execute("SELECT count(*) FROM document_section WHERE is_note").fetchone()[0]
            tables = con.execute("SELECT tables FROM document_section WHERE title = '1. 회사의 개요'").fetchone()[0]
            partial = rebuild_sections(con, ["20250314000001"])
            reasons = why_lxml(con)
        self.assertEqual(list(reasons), ["mismatched tag"])
        self.assertEqual([(r, f, line) for r, f, line, _ in reasons["mismatched tag"]], [("20250314000001", "20250314000001_00001.xml", 1)])
        self.assertEqual(first, second)
        self.assertEqual((first["documents"], first["files"], first["files_failed"], first["sections"], first["tables"]), (2, 4, 0, 9 + 6 + 6 + 1, 1))  # ATTACH_XML은 절 6개 (주석 2개 포함)
        self.assertEqual(first["by_parser"], {"etree": 3, "lxml": 1})
        self.assertEqual(n_sections, 22)
        self.assertEqual(parse_rows, [
            ("20250314000001", "20250314000001.xml", True, "연결감사보고서", 6, 0, "etree"),
            ("20250314000001", "20250314000001_00001.xml", True, None, 1, 0, "lxml"),  # 닫히지 않은 태그 → lxml 복구
            ("20260313001191", "20260313001191.xml", True, "사업보고서", 9, 1, "etree"),
            ("20260313001191", "20260313001191_00761.xml", True, "연결감사보고서", 6, 0, "etree"),
        ])
        self.assertEqual(note_count, 3 + 2 + 2)  # 본문 3 + ATTACH_XML 두 번("주석"과 "·1. 일반사항")
        self.assertIn('"header_rows": 2', tables)
        self.assertEqual((partial["documents"], partial["by_parser"]), (1, {"etree": 1, "lxml": 1}))


# 2026-12-03 노트북 실측(KB금융 2024.12 사업보고서 20250314001704 55657~110612행): 2025년 지주 보고서 5개를 뺀 130여 개는
# 주석 소제목이 TITLE이 아니라 `N. 제목 :` 문단이어서 주석 전체가 절 하나(최대 10만 자)였다.
NOTE_PARAGRAPH_HEADINGS_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT><DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y" ATOCID="3">I. 회사의 개요</TITLE>
<P>1. 회사의 개요 : 본문 절에서는 소제목 규칙을 쓰지 않는다.</P>
<P>2. 회사의 연혁 :</P>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y" ATOCID="10">III. 재무에 관한 사항</TITLE>
<SECTION-2><TITLE ATOC="Y" ATOCID="134">3. 연결재무제표 주석</TITLE>
<P></P>
<P>1. 지배기업의 개요 및 보고주체 : 주식회사 KB금융지주(이하 "지배기업")는 2008년 9월 29일 설립되었습니다.</P>
<P>2. 연결재무제표 작성기준 : </P>
<P><SPAN> (1) 회계기준의 적용</SPAN></P>
<P>연결실체는 2024년 1월 1일로 개시하는 회계기간부터 다음 기준서를 적용하였습니다.</P>
<P>5. 부문별공시 : 번호가 건너뛰어도 3 이내면 소제목이다.</P>
<P>9. 파생금융상품 : 네 개를 건너뛰면 소제목이 아니라 문단이다.</P>
<P>6. 금융자산과 금융부채 :</P>
<TABLE><TBODY><TR><TD>자산총계</TD><TD>1,000</TD></TR><TR><TD>부채총계</TD><TD>800</TD></TR></TBODY></TABLE>
<P>7. 상각후원가 측정 예치금</P>
<P><SPAN>(*1) 2024년 이후 실현될 이연법인세는 2024. 4. 11일에 적용한 26.4%로 측정함(단위:백만원).</SPAN><SPAN>8. 기타자산 :(1) 당기말 현재 기타자산의 구성내역은 다음과 같습니다.</SPAN></P>
<P>9. 보고기간 후 사건연결실체는 2025년 2월 5일 이사회 결의로 자기주식을 취득하여 소각할 예정입니다. 이 문단은 콜론이 없고 길어 제목 끝을 모른다.</P>
</SECTION-2>
<SECTION-2><TITLE ATOC="Y" ATOCID="135">4. 별도재무제표</TITLE><P>1. 별도 본문 : 주석 절이 아니다.</P></SECTION-2>
</SECTION-1></BODY></DOCUMENT>"""


class NoteParagraphHeadingTest(unittest.TestCase):
    def setUp(self):
        self.parsed = parse_document_xml("20250314001704.xml", NOTE_PARAGRAPH_HEADINGS_XML.encode("utf-8"))
        self.by_title = {s.title: s for s in self.parsed.sections}

    def test_numbered_paragraphs_under_note_root_become_subsections(self):
        note = self.by_title["3. 연결재무제표 주석"]
        children = [s for s in self.parsed.sections if s.parent_section_id == note.section_id]
        self.assertEqual([s.title for s in children],
                         ["1. 지배기업의 개요 및 보고주체", "2. 연결재무제표 작성기준", "5. 부문별공시", "6. 금융자산과 금융부채",
                          "7. 상각후원가 측정 예치금", "8. 기타자산", "9. 보고기간 후 사건"])
        self.assertTrue(all(s.depth == 3 and not s.explicit and s.is_note for s in children))
        self.assertEqual(children[0].path, "III. 재무에 관한 사항 > 3. 연결재무제표 주석 > 1. 지배기업의 개요 및 보고주체")
        self.assertEqual(note.paragraphs, [])  # 주석 뿌리에는 글이 남지 않는다

    def test_text_after_colon_is_first_paragraph_and_body_stays_in_its_section(self):
        self.assertEqual(self.by_title["1. 지배기업의 개요 및 보고주체"].paragraphs,
                         ['주식회사 KB금융지주(이하 "지배기업")는 2008년 9월 29일 설립되었습니다.'])
        self.assertEqual(self.by_title["2. 연결재무제표 작성기준"].paragraphs,
                         ["(1) 회계기준의 적용", "연결실체는 2024년 1월 1일로 개시하는 회계기간부터 다음 기준서를 적용하였습니다."])
        self.assertEqual(len(self.by_title["6. 금융자산과 금융부채"].tables), 1)

    def test_number_gap_over_three_stays_a_paragraph_and_colonless_heading_is_split(self):
        self.assertEqual(self.by_title["5. 부문별공시"].paragraphs,
                         ["번호가 건너뛰어도 3 이내면 소제목이다.", "9. 파생금융상품 : 네 개를 건너뛰면 소제목이 아니라 문단이다."])
        self.assertTrue(self.by_title["9. 보고기간 후 사건"].paragraphs[0].startswith("연결실체는 2025년 2월 5일 이사회 결의로"))

    def test_heading_in_the_middle_of_a_paragraph_splits_it_but_dates_do_not(self):
        # SPAN 둘이 한 P에: 앞 문장은 7번 절에 남고, "8. 기타자산 :"에서 절이 열린다. 앞 문장의 "2024. 4. 11일…(단위:백만원)"은 날짜라 제외
        self.assertEqual(self.by_title["7. 상각후원가 측정 예치금"].paragraphs,
                         ["(*1) 2024년 이후 실현될 이연법인세는 2024. 4. 11일에 적용한 26.4%로 측정함(단위:백만원)."])
        self.assertEqual(self.by_title["8. 기타자산"].paragraphs[0], "(1) 당기말 현재 기타자산의 구성내역은 다음과 같습니다.")
        self.assertNotIn("4. 11일에 적용한 26.4%로 측정함(단위", self.by_title)

    def test_fused_headings_are_split_at_body_markers(self):
        # 노트북 실측 2026-12-03: 국민카드·하나캐피탈·신한카드·신한은행 원문 (콜론 없이 제목과 본문이 한 문단)
        cases = {
            "지배기업의 개요지배기업인 주식회사 KB국민카드(이하 \"회사\")는 신용카드업 등을": ("지배기업의 개요", "지배기업인 주식회사"),
            "연결재무제표의 작성 기준가. 회계기준의 적용회사와 회사의 종속기업": ("연결재무제표의 작성 기준", "가. 회계기준의"),
            "중요한 회계정책 연결실체는 기업회계기준서 제1110호": ("중요한 회계정책", "연결실체는 기업회계"),
            "재무제표 작성기준 및 중요한 회계정책2-1 재무제표 작성기준연결회사의": ("재무제표 작성기준 및 중요한 회계정책", "2-1 재무제표"),
            "연결대상회사의 개요(1) 지배기업의 개요지배기업인 주식회사 신한은행": ("연결대상회사의 개요", "(1) 지배기업의"),
            "보고기간 후 사건연결실체는 2025년 2월 5일 이사회 결의에 의거": ("보고기간 후 사건", "연결실체는 2025년"),
            "일반사항하나캐피탈 주식회사(이하 \"당사\")와 그 종속기업": ("일반사항하나캐피탈", "주식회사(이하"),  # 어림의 한계
            # 노트북 실측 2026-12-07 (케이비캐피탈 0642): 첫 낱말 `회사의`·`공정가치란`
            "영업부문회사의 보고부문은 경영진에게 보고되는 부문으로 구성됩니다.": ("영업부문", "회사의 보고부문은"),
            "금융상품의 공정가치 측정공정가치란 합리적인 판단력과 거래의사가 있는 독립된 당사자 간의": ("금융상품의 공정가치 측정", "공정가치란"),
            # 제목 안의 `연결회사의`·`관계회사의`는 본문 첫 낱말이 아니다 → 뒤의 진짜 표식에서 자른다
            "연결회사의 개요연결회사는 2011년에 설립되어 신용카드업을 영위하고 있습니다.": ("연결회사의 개요", "연결회사는 2011년"),
            "종속기업과 관계회사의 현황당기말 현재 종속기업과 관계회사의 현황은 다음과 같습니다.": ("종속기업과 관계회사의 현황", "당기말 현재"),
            "표식이 하나도 없는 긴 글이 서른 자를 넘어가면 서른 자에서 자른다고 정했다": ("표식이 하나도 없는 긴 글이 서른 자를 넘어가면 서른", "자에서 자른다고 정했다"),
        }
        for body, (title, rest_head) in cases.items():
            with self.subTest(body=body[:20]):
                got_title, got_rest = split_fused_heading(body)
                self.assertEqual(got_title, title)
                self.assertTrue(got_rest.startswith(rest_head), got_rest)

    def test_fused_heading_opens_a_section_only_for_the_expected_number(self):
        xml = """<?xml version="1.0" encoding="utf-8"?><DOCUMENT><BODY>
<SECTION-1><TITLE ATOC="Y">3. 연결재무제표 주석</TITLE>
<P>주식회사 KB국민카드와 그 종속기업</P>
<P>1. 지배기업의 개요지배기업인 주식회사 KB국민카드(이하 "회사")는 2011년 설립되었습니다.</P>
<P>2. 연결재무제표의 작성 기준가. 회계기준의 적용회사와 회사의 종속기업의 연결재무제표는 K-IFRS에 따라 작성되었습니다.</P>
<P>1) 연결실체가 채택한 제ㆍ개정 기준서 및 해석서</P>
<P>7. 번호가 멀리 뛴 문단은 본문이다 연결실체는 그렇게 본다.</P>
</SECTION-1></BODY></DOCUMENT>"""
        parsed = parse_document_xml("x.xml", xml.encode("utf-8"))
        by_title = {s.title: s for s in parsed.sections}
        self.assertEqual([s.title for s in parsed.sections if s.note_no is not None], ["1. 지배기업의 개요", "2. 연결재무제표의 작성 기준"])
        self.assertEqual(by_title["3. 연결재무제표 주석"].paragraphs, ["주식회사 KB국민카드와 그 종속기업"])
        self.assertEqual(by_title["1. 지배기업의 개요"].paragraphs, ['지배기업인 주식회사 KB국민카드(이하 "회사")는 2011년 설립되었습니다.'])
        self.assertEqual(by_title["2. 연결재무제표의 작성 기준"].paragraphs,
                         ["가. 회계기준의 적용회사와 회사의 종속기업의 연결재무제표는 K-IFRS에 따라 작성되었습니다.",
                          "1) 연결실체가 채택한 제ㆍ개정 기준서 및 해석서", "7. 번호가 멀리 뛴 문단은 본문이다 연결실체는 그렇게 본다."])

    def test_short_heading_with_fused_sentence_is_split_but_short_titles_stay(self):
        # 노트북 실측 2026-12-07 (케이비캐피탈 첨부·본문 주석 175개 보고서 2,924절): 굵은 소제목 뒤에 첫 문장이 같은 <P>에 있고
        # 전체가 40자 이내 → 전에는 통째로 제목이 되고 문장은 글에서 사라졐다. 문장으로 끝나면 표식에서 나눈다
        xml = """<?xml version="1.0" encoding="utf-8"?><DOCUMENT><BODY>
<SECTION-1><TITLE ATOC="Y">5. 재무제표 주석</TITLE>
<P><SPAN USERMARK="B">1. 일반사항</SPAN></P>
<P>회사는 1989년에 설립되었습니다.</P>
<P><SPAN USERMARK="B">2. 종속기업 (이하 '연결회사')</SPAN></P>
<P><SPAN USERMARK="B">3. 사채</SPAN> (1) 당기말과 전기말 현재 사채의 종류별 내역은 다음과 같습니다.</P>
<P><SPAN USERMARK="B">4. 차입부채</SPAN>당기말 및 전기말 현재 차입부채의 내용은 다음과 같습니다.</P>
<P><SPAN USERMARK="B">5. 중요한 회계정책</SPAN>다음은 재무제표 작성에 적용된 중요한 회계정책입니다. 회사는 기준서를 따릅니다.</P>
</SECTION-1></BODY></DOCUMENT>"""
        parsed = parse_document_xml("x.xml", xml.encode("utf-8"))
        notes = [s for s in parsed.sections if s.note_no is not None]
        self.assertEqual([s.title for s in notes], ["1. 일반사항", "2. 종속기업 (이하 '연결회사')", "3. 사채", "4. 차입부채", "5. 중요한 회계정책"])
        self.assertEqual(notes[0].paragraphs, ["회사는 1989년에 설립되었습니다."])
        self.assertEqual(notes[1].paragraphs, [])                                   # 표식("이하 ")이 있어도 문장이 아니면 제목 그대로
        self.assertEqual(notes[2].paragraphs, ["(1) 당기말과 전기말 현재 사채의 종류별 내역은 다음과 같습니다."])
        self.assertEqual(notes[3].paragraphs, ["당기말 및 전기말 현재 차입부채의 내용은 다음과 같습니다."])
        self.assertEqual(notes[4].paragraphs, ["다음은 재무제표 작성에 적용된 중요한 회계정책입니다. 회사는 기준서를 따릅니다."])  # 40자 초과 → fused, "다음은 " 표식

    def test_rule_only_applies_under_note_sections(self):
        self.assertEqual(self.by_title["I. 회사의 개요"].paragraphs,
                         ["1. 회사의 개요 : 본문 절에서는 소제목 규칙을 쓰지 않는다.", "2. 회사의 연혁 :"])
        self.assertEqual(self.by_title["4. 별도재무제표"].paragraphs, ["1. 별도 본문 : 주석 절이 아니다."])
        self.assertNotIn("1. 회사의 개요", self.by_title)

    def test_title_based_notes_of_2025_reports_are_unchanged(self):
        parsed = parse_document_xml("x.xml", LENIENT_XML.encode("utf-8"))
        titles = [s.title for s in parsed.sections]
        self.assertEqual(titles.count("1. 지배기업의 개요 (연결)"), 1)
        self.assertNotIn("1. 지배기업", [s.title for s in parsed.sections if s.note_no is not None])


AMEND_XML = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="dart4.xsd">
<DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME>
<COMPANY-NAME AREGCIK="00000000">테스트캐피탈 주식회사</COMPANY-NAME>
<BODY>
<SECTION-1><TITLE ATOC="Y" ATOCID="1">정 정 신 고 (보고)</TITLE>
<P>2. 정정대상 공시서류의 최초제출일 : 2026년 3월 13일</P>
<P>3. 정정사항</P>
<TABLE><THEAD><TR><TH>항 목</TH><TH>정정사유</TH><TH>정 정 전</TH><TH>정 정 후</TH></TR></THEAD>
<TBODY><TR><TD>III. 재무에 관한 사항 3. 연결재무제표주석</TD><TD>주석 내용 누락</TD><TD>(주1) 정정 전</TD><TD>(주2) 정정 후</TD></TR></TBODY></TABLE>
<P>(주1) 정정 전 3. 연결재무제표 주석 (주2) 정정 후 3. 연결재무제표 주석</P>
<P>제37기 2025년 12월 31일 현재</P>
<P>1. 일반사항지배회사인 테스트캐피탈 주식회사의 개요는 다음과 같습니다.</P>
<TABLE><THEAD><TR><TH>주주명</TH><TH>지분율</TH></TR></THEAD><TBODY><TR><TD>지주</TD><TD>100</TD></TR></TBODY></TABLE>
<P>2. 중요한 회계정책다음은 연결재무제표 작성에 적용된 중요한 회계정책입니다.</P>
<P>(주3) 정정 전 5. 재무제표 주석</P>
<P>(주4) 정정 후</P>
<P>5. 재무제표 주석</P>
<P>주석</P>
<P>1. 일반사항</P>
<P>회사는 1989년 9월에 설립되었습니다.</P>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y" ATOCID="2">I. 회사의 개요</TITLE>
<P>(주1) 정정 전 이 글은 정정신고 절 밖이라 문단으로 남는다.</P>
</SECTION-1>
</BODY>
</DOCUMENT>
"""


class AmendmentSectionTest(unittest.TestCase):
    """정정신고 절에 통째로 붙은 정정 후 글을 `(주N) 정정 전/후` 표식마다 하위 절로 나눈다 (2026-12-07, 케이비캐피탈 0642 모양)."""

    @classmethod
    def setUpClass(cls):
        cls.parsed = parse_document_xml("20260317000642.xml", AMEND_XML.encode("utf-8"))
        cls.by_title = {s.title: s for s in cls.parsed.sections}

    def test_markers_open_subsections_under_amendment_root(self):
        root = self.by_title["정 정 신 고 (보고)"]
        self.assertEqual(root.paragraphs, ["2. 정정대상 공시서류의 최초제출일 : 2026년 3월 13일", "3. 정정사항"])
        self.assertEqual(len(root.tables), 1)  # 정정사항 표는 뿌리 절에 남는다
        before = self.by_title["(주1) 정정 전 3. 연결재무제표 주석"]
        after = self.by_title["(주2) 정정 후 3. 연결재무제표 주석"]
        self.assertEqual((before.depth, after.depth), (2, 2))
        self.assertEqual((before.paragraphs, before.tables), ([], []))  # 정정 전은 비어 있다 ("주석 내용 누락")
        self.assertEqual(after.path, "정 정 신 고 (보고) > (주2) 정정 후 3. 연결재무제표 주석")
        self.assertEqual(after.paragraphs, ["제37기 2025년 12월 31일 현재"])
        self.assertTrue(after.is_note)

    def test_note_headings_split_inside_amended_copy(self):
        after = self.by_title["(주2) 정정 후 3. 연결재무제표 주석"]
        general, = [s for s in self.parsed.sections if s.title == "1. 일반사항" and s.parent_section_id == after.section_id]
        self.assertEqual(general.path, "정 정 신 고 (보고) > (주2) 정정 후 3. 연결재무제표 주석 > 1. 일반사항")
        self.assertEqual(general.paragraphs, ["지배회사인 테스트캐피탈 주식회사의 개요는 다음과 같습니다."])
        self.assertEqual(len(general.tables), 1)  # 표는 소제목 절로 들어간다
        self.assertTrue(general.is_note)
        policy = self.by_title["2. 중요한 회계정책"]
        self.assertEqual(policy.parent_section_id, after.section_id)

    def test_marker_without_subject_takes_next_short_paragraph_as_title(self):
        self.assertIn("(주3) 정정 전 5. 재무제표 주석", self.by_title)
        after = self.by_title["(주4) 정정 후 5. 재무제표 주석"]
        self.assertEqual(after.path, "정 정 신 고 (보고) > (주4) 정정 후 5. 재무제표 주석")
        self.assertEqual(after.paragraphs, ["주석"])
        general = [s for s in self.parsed.sections if s.title == "1. 일반사항" and s.parent_section_id == after.section_id]
        self.assertEqual(len(general), 1)
        self.assertEqual(general[0].paragraphs, ["회사는 1989년 9월에 설립되었습니다."])

    def test_following_top_section_is_unaffected_and_marker_outside_root_stays_paragraph(self):
        overview = self.by_title["I. 회사의 개요"]
        self.assertEqual((overview.depth, overview.path), (1, "I. 회사의 개요"))
        self.assertEqual(overview.paragraphs, ["(주1) 정정 전 이 글은 정정신고 절 밖이라 문단으로 남는다."])
