"""T9 재무 숫자(라우터 규칙 + DuckDB 단계, 0015 결정 4) 테스트. Neo4j·LLM 없이 — 근거 조각은 가짜 드라이버.

확인하는 것
1) 라우터: "회사 + ROE·자산총계·순이익…" → financials. 연도·연결/별도 빈칸. 예측치·BIS·부채비율 질문은 보내지 않는다(평가 n002)
2) 실행: 공시 숫자는 관계 표 행(FINANCIAL, 근거 접수번호), 비율은 파생 값(규칙 문구, ROE 분자 표시), 판정 없음 줄
3) 표에 없는 연도는 다음 해 보고서의 전기 칸으로 숫자를 채우고, 비율은 "자료에 없음"으로 적는다
4) 지주는 연결이 기본, 질문이 별도를 말했는데 별도가 없으면 연결로 하고 그 사실을 적는다. 숫자가 없는 회사는 안내 한 줄
5) 근거 조각은 그 사업보고서에서 숫자가 나온 표 — 연결이면 연결 재무상태표·포괄손익계산서, 별도면 별도 표 (T8에 rcept·섹션이 넘어간다)
"""

from datetime import date

from src.graph import query as Q
from src.graph.router import route
from src.loaders.duckdb_store import connect
from tests.helpers import FakeResult, TempDuckDBTestCase
from tests.test_financial_ratio import HANA, R2025, fixture, load

BANK = "00000011"
TODAY = date(2026, 12, 3)


class EvidenceDriver:
    def __init__(self):
        self.calls = []

    def execute_query(self, query, database_=None, **params):
        self.calls.append(params)
        return FakeResult([])


class GraphFinancialsTest(TempDuckDBTestCase):
    def setUp(self):
        super().setUp()
        self.con = connect()
        self.addCleanup(self.con.close)
        for code, name in ((HANA, "하나금융지주"), (BANK, "하나은행")):
            self.con.execute("INSERT INTO corp VALUES (?, ?, NULL, NULL, now())", [code, name])
        self.con.execute("INSERT INTO target_corp VALUES (?, '하나금융지주', 'holding', NULL, NULL, NULL, '2025', now())", [HANA])
        self.con.execute("INSERT INTO target_corp VALUES (?, '하나은행', 'subsidiary', ?, 100.0, NULL, '2025', now())", [BANK, HANA])
        load(self.con, fixture(), "CFS")

    def step(self, q):
        plan = route(q, self.con, today=TODAY)
        self.assertIsNotNone(plan, q)
        self.assertEqual([s.template for s in plan.steps], ["financials"], q)
        return plan.steps[0].params

    def test_router(self):
        self.assertEqual(self.step("하나금융지주의 ROE 추이는?"), {"corp": HANA, "years": None, "fs_div": None})
        self.assertEqual(self.step("하나금융지주 2024년과 2025년 별도 자산총계는?"), {"corp": HANA, "years": ["2024", "2025"], "fs_div": "OFS"})
        self.assertEqual(self.step("하나은행의 재무 건전성은 어떤가?")["corp"], BANK)
        # 범위는 사이 연도까지 (평가 f004)
        self.assertEqual(self.step("하나금융지주의 2023년부터 2025년까지 연결 ROE 추이는 어떤가?")["years"], ["2023", "2024", "2025"])
        self.assertEqual(self.step("하나금융지주 2022~2024년 순이익은?")["years"], ["2022", "2023", "2024"])
        for q in ("하나금융지주가 2025년 사업보고서에서 제시한 2027년 예상 당기순이익은 얼마인가?",
                  "2025년 말 기준 하나은행의 BIS 총자본비율은 몇 %인가?", "하나금융지주의 부채비율은?",
                  "ROE가 가장 높은 금융지주는?"):   # 회사가 없으면 규칙이 고르지 않는다
            plan = route(q, self.con, today=TODAY)
            self.assertFalse(plan and plan.steps[0].template == "financials", q)

    def test_context_facts_and_ratios(self):
        driver = EvidenceDriver()
        ctx = Q.build_context("하나금융지주 2025년 ROE는?", driver, self.con, today=TODAY)
        self.assertEqual(ctx.plan.rule, "재무 숫자")
        self.assertEqual({r["rel"] for r in ctx.relations}, {"FINANCIAL"})
        self.assertEqual({r["source_rcept_no"] for r in ctx.relations}, {R2025})
        assets = next(r for r in ctx.relations if r["dst"].startswith("자산총계"))
        self.assertEqual(assets["value"], "674,590,676,000,000원 (연결, 당기)")
        roe = next(d for d in ctx.derived if d.get("kind") == "roe")
        self.assertEqual(roe["value"], "ROE 8.97%")
        self.assertIn("지배주주 순이익", roe["rule"])
        self.assertIn("전기 칸", roe["rule"])
        self.assertTrue(any("판정" in d["rule"] for d in ctx.derived))
        text = Q.to_text(ctx)
        self.assertIn("ROE 8.97%", text)
        self.assertIn(R2025, text)
        # 근거 조각: 그 보고서의 재무 절
        self.assertEqual(driver.calls[0]["rcepts"], [R2025])
        self.assertIn("연결 재무상태표", driver.calls[0]["sections"])   # 숫자가 나온 원본 표 (연결)
        self.assertNotIn("요약재무정보", driver.calls[0]["sections"])

    def test_missing_year_uses_next_report_frmtrm(self):
        ctx = Q.build_context("하나금융지주 2024년 자산총계는?", EvidenceDriver(), self.con, today=TODAY)
        self.assertEqual([(r["dst"], r["value"]) for r in ctx.relations if r["dst"].startswith("자산총계")],
                         [("자산총계 (2024 사업연도)", "637,847,513,000,000원 (연결, 2025 사업보고서의 전기 칸)")])
        self.assertTrue(any("2024 사업연도 재무제표는 수집된 자료에 없음" in d["value"] for d in ctx.derived))

    def test_fs_div_fallback_and_no_data(self):
        ctx = Q.build_context("하나금융지주 별도 기준 ROE는?", EvidenceDriver(), self.con, today=TODAY)
        self.assertEqual(ctx.steps[0].params["fs_div_used"], "CFS")
        self.assertTrue(any("별도 재무제표가 없어 연결로" in d["value"] for d in ctx.derived))
        empty = Q.build_context("하나은행 ROE는?", EvidenceDriver(), self.con, today=TODAY)
        self.assertEqual(empty.relations, [])
        self.assertIn("재무 숫자가 없습니다", empty.derived[0]["value"])

    def test_evidence_sections_pick_statement_tables(self):
        # 노트북 조각 경로(2026-12-03, 신한지주·우리은행 사업보고서)로: 연결/별도 근거 섹션이 맞는 표만 고르는지
        from src.graph.templates import EVIDENCE_SECTIONS
        paths = {
            "III. 재무에 관한 사항 > 1. 요약재무정보": None,
            "III. 재무에 관한 사항 > 2. 연결재무제표 > 2-1. 연결 재무상태표": "CFS",
            "III. 재무에 관한 사항 > 2. 연결재무제표 > 2-2. 연결 포괄손익계산서": "CFS",
            "III. 재무에 관한 사항 > 2. 연결재무제표 > 2-3. 연결 자본변동표": None,
            "III. 재무에 관한 사항 > 4. 재무제표 > 4-1. 재무상태표": "OFS",
            "III. 재무에 관한 사항 > 4. 재무제표 > 4-2. 포괄손익계산서": "OFS",
            "III. 재무에 관한 사항 > 4. 재무제표 > 4-4. 현금흐름표": None,
            "II. 사업의 내용 > 5. 재무건전성 등 기타 참고사항": None,
        }
        for div in ("CFS", "OFS"):
            secs = EVIDENCE_SECTIONS[f"financial_account:{div}"]
            for path, want in paths.items():
                self.assertEqual(any(x in path for x in secs), want == div, (div, path))

