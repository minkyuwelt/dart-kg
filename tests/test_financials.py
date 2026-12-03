"""재무제표 적재(src/loaders/financials.py)·수집 묶음(collect_financials)·Dagster 자산(financials)·스케줄·백필 계획 테스트. DART API를 호출하지 않는다.

확인하는 것
1) fixture → 표 행 변환: 272행, fs_div·row_seq·stlm_dt 붙음, 빈 금액 NULL, 금액이 BIGINT 정수로 들어감. 자본변동표의 (sj_div, account_id, ord) 반복이 row_seq로 구별됨
2) upsert 멱등: 두 번 넣어도 272행. 정정본(다른 rcept_no)은 새 행이 되고 financial_account_current는 큰 rcept_no만 보여 준다
3) rebuild: 원본(CFS·OFS 두 키)에서 표를 다시 만들어도 같은 수. raw_bodies처럼 rcept_no로만 걸러 OFS를 버리지 않는다
4) collect_financials: 응답 2건을 rcept_no 포함 키로 원본에 저장하고 표에 넣는다 (가짜 수집기)
5) financials 자산: 목록에 없으면 0건, 분기 파티션은 0건, 사업보고서가 있으면 수집
6) daily_financials 스케줄: 사업보고서만 run을 만들고 분기는 안 만든다
7) backfill 계획: financials 완료 기록과 사업보고서 필터
"""

import copy
import json
from datetime import date, datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import dagster as dg

from src.collectors.disclosure_list import ApiPage, make_request_key
from src.collectors.financial import ENDPOINT
from src.loaders import collect
from src.loaders.collect import collect_financials
from src.loaders.duckdb_store import connect, save_raw, upsert_disclosures
from src.loaders.financials import (
    fs_div_of_key,
    normalize_rows,
    rebuild_financials,
    statements_without_assets,
    upsert_financial_accounts,
)
from src.pipeline import definitions
from src.pipeline.backfill_reports import plan_partitions
from tests.helpers import TempDuckDBTestCase
from tests.test_backfill import report_targets
from tests.test_report_details import disclosure_row

KST = ZoneInfo("Asia/Seoul")
HANA = "00547583"
RCEPT = "20260814004019"
FIXTURE = Path(__file__).parent / "fixtures" / "fnlttSinglAcntAll_hana_2025_cfs.json"


def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def ofs_like(body: dict, rcept_no: str = RCEPT) -> dict:
    """fixture를 별도(OFS) 응답처럼 — 앞 100행만, rcept_no 바꿔치기 가능. 실제 OFS는 167행이었다(2026-12-03 노트북)."""
    out = copy.deepcopy(body)
    out["list"] = out["list"][:100]
    for r in out["list"]:
        r["rcept_no"] = rcept_no
    return out


class NormalizeTest(TempDuckDBTestCase):
    def test_rows_get_fs_div_stlm_dt_and_integer_amounts(self):
        rows = normalize_rows(fixture(), "CFS")
        self.assertEqual(len(rows), 272)
        self.assertTrue(all(r["fs_div"] == "CFS" and r["stlm_dt"] == date(2025, 12, 31) for r in rows))
        self.assertEqual([r["row_seq"] for r in rows], list(range(272)))
        # 자본변동표: 같은 (sj_div, account_id, ord)가 열마다 반복된다 → 옛 기본키였다면 272행이 200행으로 줄었을 것
        self.assertLess(len({(r["sj_div"], r["account_id"], r["ord"]) for r in rows}), 272)
        assets = next(r for r in rows if r["sj_div"] == "BS" and r["account_id"] == "ifrs-full_Assets")
        self.assertEqual((assets["thstrm_amount"], assets["ord"]), (674_590_676_000_000, int(assets["ord"])))
        # 빈 문자열 → None (하나금융지주 2025 CFS: 당기 7, 전기 3, 전전기 7)
        self.assertEqual([sum(r[k] is None for r in rows) for k in ("thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount")], [7, 3, 7])

    def test_no_data_and_bad_fs_div(self):
        self.assertEqual(normalize_rows({"status": "013", "message": "조회된 데이타가 없습니다."}, "CFS"), [])
        with self.assertRaises(ValueError):
            normalize_rows(fixture(), "ALL")

    def test_fs_div_of_key(self):
        self.assertEqual(fs_div_of_key(make_request_key({"corp_code": HANA, "fs_div": "OFS", "rcept_no": RCEPT})), "OFS")
        self.assertIsNone(fs_div_of_key(make_request_key({"corp_code": HANA})))


class UpsertAndViewTest(TempDuckDBTestCase):
    def test_idempotent_and_current_view_picks_latest_amendment(self):
        body = fixture()
        with connect() as con:
            self.assertEqual(upsert_financial_accounts(con, normalize_rows(body, "CFS")), 272)
            upsert_financial_accounts(con, normalize_rows(body, "CFS"))
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account").fetchone()[0], 272)
            # 금액이 정수 그대로 (float로 변질되지 않음)
            self.assertEqual(con.execute("SELECT thstrm_amount FROM financial_account WHERE sj_div='BS' AND account_id='ifrs-full_Assets'").fetchone()[0],
                             674_590_676_000_000)
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account WHERE thstrm_amount IS NULL").fetchone()[0],
                             sum(r["thstrm_amount"] == "" for r in body["list"]))
            # 원본(3월) 접수번호로 같은 내용이 먼저 들어와 있었다고 치면, 정정본이 새 행이 되고 뷰는 정정본만
            upsert_financial_accounts(con, normalize_rows(ofs_like(body, "20260316001292"), "CFS"))
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account").fetchone()[0], 372)
            self.assertEqual(con.execute("SELECT count(*), min(rcept_no) FROM financial_account_current").fetchone(), (272, RCEPT))
            # 별도(OFS)는 fs_div가 달라 따로 유효
            upsert_financial_accounts(con, normalize_rows(ofs_like(body), "OFS"))
            self.assertEqual(con.execute("SELECT fs_div, count(*) FROM financial_account_current GROUP BY 1 ORDER BY 1").fetchall(),
                             [("CFS", 272), ("OFS", 100)])


class RebuildTest(TempDuckDBTestCase):
    def test_rebuild_from_raw_keeps_both_fs_divs(self):
        body = fixture()
        params = {"corp_code": HANA, "bsns_year": "2025", "reprt_code": "11011"}
        with connect() as con:
            save_raw(con, ENDPOINT, make_request_key({**params, "fs_div": "CFS", "rcept_no": RCEPT}), body)
            save_raw(con, ENDPOINT, make_request_key({**params, "fs_div": "OFS", "rcept_no": RCEPT}), ofs_like(body))
            save_raw(con, ENDPOINT, make_request_key({**params, "fs_div": "CFS"}), {"status": "013", "message": "없음"})
            save_raw(con, "hyslrSttus.json", make_request_key(params), body)   # 다른 endpoint는 안 본다
            stats = rebuild_financials(con)
            self.assertEqual((stats["responses"], stats["rows"], stats["reports"]), (2, 372, 1))
            self.assertEqual(con.execute("SELECT fs_div, count(*) FROM financial_account GROUP BY 1 ORDER BY 1").fetchall(),
                             [("CFS", 272), ("OFS", 100)])
            rebuild_financials(con)
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account").fetchone()[0], 372)


class CollectFinancialsTest(TempDuckDBTestCase):
    def test_saves_two_raw_responses_with_rcept_no_and_loads_rows(self):
        body = fixture()
        pages = {"CFS": body, "OFS": ofs_like(body)}

        def fake_fetch(api_key, corp_code, bsns_year, reprt_code, fs_div):
            params = {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code, "fs_div": fs_div}
            return ApiPage(ENDPOINT, make_request_key(params), pages[fs_div])

        with connect() as con, mock.patch.object(collect, "fetch_financial_statements", side_effect=fake_fetch):
            stats = collect_financials(con, "KEY", HANA, "2025", "11011")
            self.assertEqual((stats["api_calls"], stats["no_data"], stats["rows"], stats["rcept_no"]), (2, 0, {"CFS": 272, "OFS": 100}, RCEPT))
            keys = sorted(k for (k,) in con.execute("SELECT request_key FROM raw_api_response WHERE endpoint = ?", [ENDPOINT]).fetchall())
            self.assertEqual(keys, [make_request_key({"corp_code": HANA, "bsns_year": "2025", "reprt_code": "11011", "fs_div": d, "rcept_no": RCEPT})
                                    for d in ("CFS", "OFS")])
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account").fetchone()[0], 372)

    def test_no_data_keeps_raw_only(self):
        no_data = {"status": "013", "message": "조회된 데이타가 없습니다."}
        with connect() as con, mock.patch.object(collect, "fetch_financial_statements",
                                                 side_effect=lambda *a: ApiPage(ENDPOINT, make_request_key({"fs_div": a[-1]}), no_data)):
            stats = collect_financials(con, "KEY", HANA, "2025", "11011")
            self.assertEqual((stats["no_data"], stats["rcept_no"], stats["rows"]), (2, None, {"CFS": 0, "OFS": 0}))
            self.assertEqual(con.execute("SELECT count(*) FROM raw_api_response WHERE endpoint = ?", [ENDPOINT]).fetchone()[0], 2)
            self.assertEqual(con.execute("SELECT count(*) FROM financial_account").fetchone()[0], 0)


class FinancialsAssetTest(TempDuckDBTestCase):
    def extra_env(self):
        return {"DART_API_KEY": "FAKEKEY"}

    def setUp(self):
        super().setUp()
        self.instance = self.enterContext(dg.instance_for_test())
        self.instance.add_dynamic_partitions("corp", [HANA])
        with connect() as con:
            con.execute("INSERT INTO corp VALUES (?, '하나금융지주', '086790', NULL, now())", [HANA])
            upsert_disclosures(con, [disclosure_row("20260316001292", "사업보고서 (2025.12)", "20260316", corp_code=HANA),
                                     disclosure_row(RCEPT, "[기재정정]사업보고서 (2025.12)", "20260814", corp_code=HANA),
                                     disclosure_row("20250514000100", "분기보고서 (2025.03)", "20250514", corp_code=HANA)])

    def materialize(self, report: str):
        return dg.materialize([definitions.financials], partition_key=dg.MultiPartitionKey({"corp": HANA, "report": report}), instance=self.instance)

    @mock.patch.object(definitions, "collect_financials")
    def test_skips_quarterly_and_unlisted_without_api_calls(self, collect_fn):
        for report in ("2025-11013", "2024-11011"):
            result = self.materialize(report)
            self.assertTrue(result.success)
            meta = result.asset_materializations_for_node("financials")[0].metadata
            self.assertEqual(meta["api_calls"].value, 0, report)
            self.assertIn("skipped", meta)
        collect_fn.assert_not_called()

    @mock.patch.object(definitions, "collect_financials",
                       return_value={"api_calls": 2, "statuses": {"CFS": "000", "OFS": "000"}, "no_data": 0, "rows": {"CFS": 272, "OFS": 167}, "rcept_no": RCEPT})
    def test_collects_annual_report(self, collect_fn):
        result = self.materialize("2025-11011")
        self.assertTrue(result.success)
        self.assertEqual(collect_fn.call_args.args[2:], (HANA, "2025", "11011"))
        meta = result.asset_materializations_for_node("financials")[0].metadata
        self.assertEqual(meta[definitions.LISTED_RCEPT_NO_METADATA_KEY].value, RCEPT)
        self.assertTrue(meta["rcept_no_matches_listing"].value)
        self.assertEqual(meta["rows"].value, {"CFS": 272, "OFS": 167})

    def test_check_warns_when_a_statement_lacks_assets(self):
        body = fixture()
        with connect() as con:
            upsert_financial_accounts(con, normalize_rows(body, "CFS"))
            self.assertEqual(statements_without_assets(con), 0)
            without_assets = ofs_like(body)
            without_assets["list"] = [r for r in without_assets["list"] if r["account_id"] != "ifrs-full_Assets"]
            upsert_financial_accounts(con, normalize_rows(without_assets, "OFS"))
            self.assertEqual(statements_without_assets(con), 1)
        result = definitions.financials_have_assets()
        self.assertFalse(result.passed)
        self.assertEqual(result.metadata["statements_without_assets"].value, 1)


class DailyFinancialsScheduleTest(TempDuckDBTestCase):
    """DuckDB를 열지 않고 disclosures 메타데이터로 사업보고서만 run을 만든다."""

    def setUp(self):
        super().setUp()
        self.instance = self.enterContext(dg.instance_for_test())
        self.instance.add_dynamic_partitions("corp", [HANA])

    def evaluate(self, now: datetime):
        ctx = dg.build_schedule_context(instance=self.instance, scheduled_execution_time=now)
        return [r for r in definitions.daily_financials(ctx) if isinstance(r, dg.RunRequest)]

    def test_only_annual_reports_become_runs(self):
        now = datetime.now(tz=KST)   # 실행 기록 시각이 '지금'이라 평가 시각도 지금이어야 최근 며칠 안에 든다
        self.instance.report_runless_asset_event(dg.AssetMaterialization(
            asset_key=definitions.disclosures.key, partition=f"{HANA}|2026-03-01",
            metadata={"corp_code": HANA, definitions.PERIODIC_REPORTS_METADATA_KEY: dg.MetadataValue.json({"2025-11011": "20260316001292", "2025-11014": "20251114000001"})},
        ))
        with mock.patch("src.loaders.duckdb_store.duckdb.connect", side_effect=AssertionError("스케줄이 DuckDB를 열었다")):
            runs = self.evaluate(now)
        self.assertEqual([r.partition_key for r in runs], [f"{HANA}|2025-11011"])
        self.assertTrue(runs[0].run_key.startswith("financials|"))
        # 처리 기록이 같은 접수번호면 건너뛴다
        self.instance.report_runless_asset_event(dg.AssetMaterialization(
            asset_key=definitions.financials.key, partition=f"{HANA}|2025-11011",
            metadata={definitions.LISTED_RCEPT_NO_METADATA_KEY: "20260316001292"}))
        self.assertEqual(self.evaluate(now), [])


class BackfillPlanTest(TempDuckDBTestCase):
    def setUp(self):
        super().setUp()
        self.instance = self.enterContext(dg.instance_for_test())
        self.instance.add_dynamic_partitions("corp", [HANA])
        report_targets(self.instance, [HANA])

    def test_plans_annual_reports_only_and_skips_done(self):
        with connect() as con:
            upsert_disclosures(con, [disclosure_row("20260316001292", "사업보고서 (2025.12)", "20260316", corp_code=HANA),
                                     disclosure_row("20250514000100", "분기보고서 (2025.03)", "20250514", corp_code=HANA),
                                     disclosure_row("20250314000100", "사업보고서 (2024.12)", "20250314", corp_code=HANA)])
            # report_details 완료 기록은 financials 계획에 영향이 없다
            self.instance.report_runless_asset_event(dg.AssetMaterialization(asset_key=definitions.report_details.key, partition=f"{HANA}|2025-11011"))
            keys = [str(k) for k in plan_partitions(self.instance, con, 2021, None, asset=definitions.financials, reprt_codes=definitions.FINANCIAL_REPORT_CODES)]
            self.assertEqual(keys, [f"{HANA}|2025-11011", f"{HANA}|2024-11011"])
            self.instance.report_runless_asset_event(dg.AssetMaterialization(asset_key=definitions.financials.key, partition=f"{HANA}|2025-11011"))
            keys = [str(k) for k in plan_partitions(self.instance, con, 2021, None, asset=definitions.financials, reprt_codes=definitions.FINANCIAL_REPORT_CODES)]
            self.assertEqual(keys, [f"{HANA}|2024-11011"])
