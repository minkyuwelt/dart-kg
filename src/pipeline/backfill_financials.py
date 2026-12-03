"""financials 자산(0015 재무제표) 백필을 프로세스 하나에서 실행한다.

실행 (저장소 루트에서, dagster dev는 꺼 둔 상태로, 공시 목록 백필이 끝난 뒤):
    DAGSTER_HOME=$PWD/dagster_home python -m src.pipeline.backfill_financials --dry-run   # 계획만 (API 호출 없음)
    DAGSTER_HOME=$PWD/dagster_home python -m src.pipeline.backfill_financials             # 실행

src/pipeline/backfill_reports.py와 같은 방식이고 계획 함수도 같은 것을 쓴다. 다른 점:
    - 보고서 종류는 사업보고서(11011)만 (0015 결정 1). 2021~2025 × 사업보고서를 내는 31곳 × 2건(CFS·OFS) ≈ 310건
    - 보고서 하나 = 파티션 하나 = API 2건
    - 끝나고 다시 만들 관계 테이블이 없다. 적재는 collect_financials가 바로 한다
    - 이미 완료로 기록된 파티션(financials 자산 실행 기록)은 건너뛴다 → 중간에 멈춰도 다시 실행하면 이어서 한다

DuckDB 쓰기 연결을 처음부터 끝까지 하나만 연다. 실행 중에는 노트북·dagster dev에서 DuckDB를 열지 말 것.
"""

import argparse
import sys

import dagster as dg

from src.collectors.corp_code import get_api_key
from src.loaders.collect import collect_financials
from src.loaders.periodic_reports import FIRST_REPORT_YEAR, split_report_partition_key
from src.pipeline.backfill_common import (
    open_connection,
    require_dagster_home,
    run_backfill,
)
from src.pipeline.backfill_reports import plan_partitions
from src.pipeline.definitions import FINANCIAL_REPORT_CODES, financials

CALLS_PER_REPORT = 2  # CFS + OFS


def run(args: argparse.Namespace) -> int:
    if not require_dagster_home():
        return 2
    instance = dg.DagsterInstance.get()
    con = open_connection(read_only=args.dry_run)
    if con is None:
        return 1

    with con:
        keys = plan_partitions(instance, con, args.from_year, args.corp, asset=financials, reprt_codes=FINANCIAL_REPORT_CODES)
        corps = sorted({k.keys_by_dimension["corp"] for k in keys})
        print(f"백필할 사업보고서 {len(keys):,}개 (회사 {len(corps)}곳, 완료된 파티션 제외), API 호출 {len(keys) * CALLS_PER_REPORT:,}건")
        print(f"호출 상한 --max-calls {args.max_calls:,}건")
        if args.dry_run or not keys:
            return 0

        api_key = get_api_key()

        def call_one(key):
            corp_code, report = key.keys_by_dimension["corp"], key.keys_by_dimension["report"]
            bsns_year, reprt_code = split_report_partition_key(report)
            return collect_financials(con, api_key, corp_code, bsns_year, reprt_code)

        def on_success(key, stats):
            corp_code, report = key.keys_by_dimension["corp"], key.keys_by_dimension["report"]
            instance.report_runless_asset_event(
                dg.AssetMaterialization(asset_key=financials.key, partition=str(key),
                                        metadata={"corp_code": corp_code, "report": report, "source": "src.pipeline.backfill_financials",
                                                  "api_calls": stats["api_calls"], "no_data": stats["no_data"],
                                                  "rows": dg.MetadataValue.json(stats["rows"]), "rcept_no": stats["rcept_no"] or "없음"})
            )

        def progress(i, n, run):
            print(f"  {i:,}/{n:,} 보고서, 호출 {run.calls:,}건, {run.elapsed_min:.1f}분", flush=True)

        result = run_backfill(keys, call_one, cost_per_item=CALLS_PER_REPORT, max_calls=args.max_calls, on_success=on_success, label=str,
                              progress_every=20, progress=progress)
        result.print_tail()
        print(f"완료 보고서 {result.succeeded:,}개, API 호출 {result.calls:,}건, 실패 {len(result.failures)}개")
        n_rows, n_reports = con.execute("SELECT count(*), count(DISTINCT rcept_no) FROM financial_account").fetchone()
        print(f"financial_account: {n_rows:,}행, 보고서 {n_reports:,}개")
    return 0 if result.ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="financials 자산(재무제표) 백필 (프로세스 하나에서 실행)")
    parser.add_argument("--from-year", type=int, default=FIRST_REPORT_YEAR, help=f"시작 사업연도 (기본 {FIRST_REPORT_YEAR})")
    parser.add_argument("--corp", action="append", help="특정 corp_code만 (여러 번 지정 가능)")
    parser.add_argument("--max-calls", type=int, default=1000, help="이 호출 수에 닿으면 멈춤 (기본 1000. 전체는 약 310건)")
    parser.add_argument("--dry-run", action="store_true", help="계획만 출력하고 API를 호출하지 않음")
    sys.exit(run(parser.parse_args()))


if __name__ == "__main__":
    main()
