"""재무 비율 뷰(financial_ratio, sql/schema.sql)와 읽기 함수(src/loaders/financial_ratio.py) 테스트. DART API를 호출하지 않는다.

확인하는 것 (fixture = 하나금융지주 2025 사업보고서 연결, 272행)
1) 2025만 있을 때: 전년 값은 그 보고서의 전기 칸(prev_source=frmtrm). ROE는 지배주주 순이익 ÷ 평균 자본총계 ≈ 8.97% (0015 검산 9.0%)
2) 전년 보고서가 있으면 그 보고서의 당기 값을 쓴다(prev_report) — 전기 칸과 값이 달라도
3) CIS가 없고 IS만 있으면 IS의 당기순이익. 별도(OFS)는 지배주주 순이익이 있어도 당기순이익으로 ROE(roe_basis=total)
4) 계정이 없거나 분모가 0이면 NULL (다른 계정으로 채우지 않는다). 자본변동표·현금흐름표의 같은 account_id는 쓰지 않는다
5) financial_table: 지주는 연결, 자회사는 별도가 처음. 그쪽이 없으면 있는 쪽. 숫자가 없으면 안내 문구
"""

import copy
import json
from pathlib import Path

from src.loaders.duckdb_store import connect
from src.loaders.financial_ratio import default_fs_div, financial_table, ratio_rows
from src.loaders.financials import normalize_rows, upsert_financial_accounts
from tests.helpers import TempDuckDBTestCase

HANA = "00547583"
BANK = "00000001"
R2025 = "20260814004019"
R2024 = "20250314000001"
FIXTURE = Path(__file__).parent / "fixtures" / "fnlttSinglAcntAll_hana_2025_cfs.json"


def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def variant(body: dict, *, rcept_no: str | None = None, year: str | None = None, corp: str | None = None, edit=None) -> dict:
    """fixture를 다른 보고서처럼. edit(row)로 행을 고치거나 None을 돌려 지운다."""
    out = copy.deepcopy(body)
    rows = []
    for r in out["list"]:
        if rcept_no:
            r["rcept_no"] = rcept_no
        if year:
            r["bsns_year"] = year
        if corp:
            r["corp_code"] = corp
        r = edit(r) if edit else r
        if r is not None:
            rows.append(r)
    out["list"] = rows
    return out


def load(con, body: dict, fs_div: str = "CFS") -> None:
    upsert_financial_accounts(con, normalize_rows(body, fs_div))


class FinancialRatioViewTest(TempDuckDBTestCase):
    def setUp(self):
        super().setUp()
        self.con = connect()
        self.addCleanup(self.con.close)

    def row(self, corp=HANA, year="2025", fs_div="CFS") -> dict:
        rows = ratio_rows(self.con, corp, fs_div, [year])
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_single_report_uses_frmtrm_for_prev(self):
        load(self.con, fixture())
        r = self.row()
        self.assertEqual((r["rcept_no"], r["prev_source"], r["prev_rcept_no"], r["roe_basis"]), (R2025, "frmtrm", None, "owners"))
        self.assertEqual((r["assets"], r["equity"], r["net_income"], r["net_income_owners"]),
                         (674_590_676_000_000, 45_645_554_000_000, 4_036_638_000_000, 4_002_882_000_000))
        self.assertEqual((r["assets_prev"], r["equity_prev"], r["net_income_prev"]),
                         (637_847_513_000_000, 43_576_927_000_000, 3_768_529_000_000))
        self.assertAlmostEqual(r["roe"], 4_002_882 / ((45_645_554 + 43_576_927) / 2), places=9)
        self.assertAlmostEqual(r["roe"], 0.0897, places=4)   # 0015 검산 ≈ 9.0%
        self.assertAlmostEqual(r["roa"], 4_036_638 / ((674_590_676 + 637_847_513) / 2), places=9)
        self.assertAlmostEqual(r["equity_ratio"], 45_645_554 / 674_590_676, places=9)
        self.assertAlmostEqual(r["net_income_growth"], (4_036_638 - 3_768_529) / 3_768_529, places=9)
        self.assertAlmostEqual(r["asset_growth"], (674_590_676 - 637_847_513) / 637_847_513, places=9)

    def test_prev_report_wins_over_frmtrm(self):
        load(self.con, fixture())

        def restated(r):   # 2024 보고서의 당기 자산총계를 2025 보고서의 전기 칸과 다르게 (재작성이 있었던 것처럼)
            if r["sj_div"] == "BS" and r["account_id"] == "ifrs-full_Assets":
                r["thstrm_amount"] = "600000000000000"
            return r
        load(self.con, variant(fixture(), rcept_no=R2024, year="2024", edit=restated))
        r = self.row()
        self.assertEqual((r["prev_source"], r["prev_rcept_no"], r["assets_prev"]), ("prev_report", R2024, 600_000_000_000_000))
        self.assertAlmostEqual(r["asset_growth"], (674_590_676 - 600_000_000) / 600_000_000, places=9)
        self.assertEqual(self.row(year="2024")["prev_source"], "frmtrm")   # 2023 보고서는 없다

    def test_is_fallback_and_ofs_uses_total_profit(self):
        def is_only(r):
            if r["sj_div"] == "CIS":
                r["sj_div"] = "IS"
            return r
        load(self.con, variant(fixture(), corp=BANK, edit=is_only), "OFS")
        r = self.row(BANK, fs_div="OFS")
        self.assertEqual((r["net_income"], r["roe_basis"]), (4_036_638_000_000, "total"))
        self.assertAlmostEqual(r["roe"], 4_036_638 / ((45_645_554 + 43_576_927) / 2), places=9)

    def test_missing_account_or_zero_gives_null(self):
        def no_bs_equity(r):   # 재무상태표의 자본총계만 지운다. 자본변동표(SCE)의 자본총계는 남아 있어도 쓰면 안 된다
            return None if r["sj_div"] == "BS" and r["account_id"] == "ifrs-full_Equity" else r
        load(self.con, variant(fixture(), edit=no_bs_equity))
        r = self.row()
        self.assertIsNone(r["equity"])
        self.assertIsNone(r["roe"])
        self.assertIsNone(r["equity_ratio"])
        self.assertIsNotNone(r["roa"])

        def zero_prev_profit(r):
            if r["account_id"] == "ifrs-full_ProfitLoss" and r["sj_div"] == "CIS":
                r["frmtrm_amount"] = "0"
            return r
        load(self.con, variant(fixture(), corp=BANK, edit=zero_prev_profit))
        self.assertIsNone(self.row(BANK)["net_income_growth"])


class FinancialTableTest(TempDuckDBTestCase):
    def setUp(self):
        super().setUp()
        self.con = connect()
        self.addCleanup(self.con.close)
        self.con.execute("INSERT INTO target_corp VALUES (?, '하나금융지주', 'holding', NULL, NULL, NULL, '2025', now())", [HANA])
        self.con.execute("INSERT INTO target_corp VALUES (?, '어느은행', 'subsidiary', ?, 100, NULL, '2025', now())", [BANK, HANA])

    def test_default_fs_div(self):
        self.assertEqual(default_fs_div("holding", ["CFS", "OFS"]), "CFS")
        self.assertEqual(default_fs_div("subsidiary", ["CFS", "OFS"]), "OFS")
        self.assertEqual(default_fs_div("subsidiary", ["CFS"]), "CFS")
        self.assertIsNone(default_fs_div("holding", []))

    def test_table_and_no_data(self):
        load(self.con, fixture(), "CFS")
        load(self.con, variant(fixture(), edit=None), "OFS")
        t = financial_table(self.con, HANA)
        self.assertEqual(t["default_fs_div"], "CFS")
        self.assertEqual([len(t["fs_divs"]["CFS"]), len(t["fs_divs"]["OFS"])], [1, 1])
        self.assertIsNone(t["note"])
        self.assertIn("투자 판단용이 아닙니다", t["disclaimer"])
        empty = financial_table(self.con, BANK)
        self.assertEqual((empty["default_fs_div"], empty["fs_divs"]["CFS"], empty["note"] is not None), (None, [], True))
