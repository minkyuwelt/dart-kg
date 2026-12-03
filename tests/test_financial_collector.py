"""재무제표 수집기(src/collectors/financial.py) 테스트. DART API를 호출하지 않는다.

확인하는 것
1) 요청 파라미터에 fs_div가 들어가고, 잘못된 fs_div·reprt_code는 호출 전에 막는다
2) 하나금융지주 2025 CFS 실제 응답 fixture의 모양: 17칸(+CIS만 thstrm_add_amount), 272행, 재무제표 종류 네 가지, 최신 정정본 rcept_no
3) 금액 문자열 → 정수 변환. 빈 문자열은 None, 숫자가 아니면 ValueError
"""

import json
import unittest
from pathlib import Path
from unittest import mock

from src.collectors.financial import (
    ACCOUNT_FIELDS,
    AMOUNT_FIELDS,
    ENDPOINT,
    OPTIONAL_FIELDS,
    fetch_financial_statements,
    parse_amount,
)

FIXTURE = Path(__file__).parent / "fixtures" / "fnlttSinglAcntAll_hana_2025_cfs.json"
HANA = "00547583"


def load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class FetchTest(unittest.TestCase):
    def test_calls_endpoint_with_fs_div(self):
        body = load_fixture()
        with mock.patch("src.collectors.financial.get_json", return_value=body) as get_json:
            page = fetch_financial_statements("KEY", HANA, "2025", "11011", "CFS")
        get_json.assert_called_once_with(
            ENDPOINT, "KEY", {"corp_code": HANA, "bsns_year": "2025", "reprt_code": "11011", "fs_div": "CFS"}
        )
        self.assertEqual(page.endpoint, ENDPOINT)
        self.assertEqual(page.request_key, f"bsns_year=2025&corp_code={HANA}&fs_div=CFS&reprt_code=11011")
        self.assertNotIn("KEY", page.request_key)
        self.assertIs(page.body, body)

    def test_rejects_bad_fs_div_and_reprt_code_before_calling(self):
        with mock.patch("src.collectors.financial.get_json") as get_json:
            with self.assertRaises(ValueError):
                fetch_financial_statements("KEY", HANA, "2025", "11011", "cfs")
            with self.assertRaises(ValueError):
                fetch_financial_statements("KEY", HANA, "2025", "11011", "ALL")
            with self.assertRaises(ValueError):
                fetch_financial_statements("KEY", HANA, "2025", "99999", "CFS")
        get_json.assert_not_called()


class FixtureShapeTest(unittest.TestCase):
    """0015에 적은 응답 모양이 fixture와 맞는지. 문서와 코드가 어긋나면 여기서 잡힌다."""

    @classmethod
    def setUpClass(cls):
        cls.body = load_fixture()
        cls.rows = cls.body["list"]

    def test_envelope(self):
        self.assertEqual(self.body["status"], "000")
        self.assertEqual(len(self.rows), 272)

    def test_every_row_has_the_17_fields_and_cis_adds_cumulative(self):
        for row in self.rows:
            extra = sorted(set(row) - set(ACCOUNT_FIELDS))
            self.assertTrue(set(ACCOUNT_FIELDS) <= set(row), row.get("account_nm"))
            if row["sj_div"] == "CIS":
                self.assertEqual(extra, OPTIONAL_FIELDS, row.get("account_nm"))
                self.assertIsNone(parse_amount(row["thstrm_add_amount"]), "사업보고서에서는 누적 칸이 빈 값")
            else:
                self.assertEqual(extra, [], row.get("account_nm"))

    def test_statement_kinds_and_latest_amendment(self):
        self.assertEqual(sorted({r["sj_div"] for r in self.rows}), ["BS", "CF", "CIS", "SCE"])
        self.assertEqual({r["rcept_no"] for r in self.rows}, {"20260814004019"})
        self.assertEqual({(r["corp_code"], r["bsns_year"], r["reprt_code"]) for r in self.rows}, {(HANA, "2025", "11011")})

    def test_amounts_parse_and_empty_means_null(self):
        empties = 0
        for row in self.rows:
            for field in AMOUNT_FIELDS:
                parsed = parse_amount(row[field])
                if row[field] == "":
                    empties += 1
                    self.assertIsNone(parsed)
                else:
                    self.assertIsInstance(parsed, int)
        self.assertGreater(empties, 0, "빈 금액이 하나는 있어야 '빈 문자열 → None' 규칙이 검사된다")

    def test_hana_2025_totals(self):
        """0015 결정 3의 ROE 검산에 쓴 숫자. 자산·자본은 BS, 순이익은 CIS에서만 읽는다."""
        def one(sj_div, account_id):
            found = [r for r in self.rows if r["sj_div"] == sj_div and r["account_id"] == account_id]
            self.assertEqual(len(found), 1, (sj_div, account_id))
            return parse_amount(found[0]["thstrm_amount"])

        self.assertEqual(one("BS", "ifrs-full_Assets"), 674_590_676_000_000)
        self.assertEqual(one("BS", "ifrs-full_Equity"), 45_645_554_000_000)
        self.assertEqual(one("CIS", "ifrs-full_ProfitLoss"), 4_036_638_000_000)
        self.assertEqual(one("CIS", "ifrs-full_ProfitLossAttributableToOwnersOfParent"), 4_002_882_000_000)

    def test_sce_repeats_account_id_per_column(self):
        sce = [r for r in self.rows if r["sj_div"] == "SCE" and r["account_id"] == "ifrs-full_ProfitLoss"]
        self.assertGreater(len(sce), 1)
        self.assertEqual(len({r["account_detail"] for r in sce}), len(sce), "열 이름(account_detail)으로 구별된다")


class ParseAmountTest(unittest.TestCase):
    def test_values(self):
        self.assertEqual(parse_amount("43339918000000"), 43_339_918_000_000)
        self.assertEqual(parse_amount("-5"), -5)
        self.assertEqual(parse_amount(" 1,234 "), 1234)
        self.assertEqual(parse_amount("0"), 0)
        self.assertIsNone(parse_amount(""))
        self.assertIsNone(parse_amount("-"))
        self.assertIsNone(parse_amount(None))

    def test_non_number_raises(self):
        with self.assertRaises(ValueError):
            parse_amount("1.5조")
