"""OpenDART 단일회사 전체 재무제표 API(fnlttSinglAcntAll.json). 0015 결정 1.

한 회사의 한 보고서에서 재무상태표(BS)·손익계산서(IS)·포괄손익계산서(CIS)·현금흐름표(CF)·자본변동표(SCE)의
모든 계정을 한 번에 받는다. 페이지 넘김 없이 호출 1건에 전체가 온다.

파라미터는 주요정보 API(src/collectors/report_detail.py)와 같은 corp_code, bsns_year, reprt_code에
**fs_div**가 하나 더 붙는다. 필수이고 값은 CFS(연결)·OFS(별도) 둘뿐이라, 보고서 하나에 2건을 부른다.

2026-12-03 하나금융지주(00547583) 2025 사업보고서 CFS 실제 응답(tests/fixtures/fnlttSinglAcntAll_hana_2025_cfs.json)에서 확인한 것:
- 행 칸 17개: rcept_no, reprt_code, bsns_year, corp_code, sj_div, sj_nm, account_id, account_nm, account_detail,
  thstrm_nm, thstrm_amount, frmtrm_nm, frmtrm_amount, bfefrmtrm_nm, bfefrmtrm_amount, ord, currency
- 포괄손익계산서(CIS) 행에만 thstrm_add_amount(당기 누적 금액)가 하나 더 있다. 사업보고서에서는 빈 문자열이고,
  분기·반기보고서에서 "당기 3개월"과 "누적"을 나누는 데 쓰인다 (0015 범위 밖, 1차에는 적재하지 않음)
- 금액 칸 이름은 `_amount`다 (`_amt`가 아니다). 값은 원 단위 정수가 문자열로 오고, 없는 값은 빈 문자열 ''이다
- rcept_no는 그 보고서의 **최신 정정본** 접수번호다 (주요정보 API와 같은 성질)
- account_id는 `ifrs-full_…`, `dart_…` 또는 '-표준계정코드 미사용-'. 마지막 것은 회사 고유 계정이라 account_nm으로만 구별된다
- 자본변동표(SCE)는 같은 account_id가 자본 항목(열)마다 반복되고, 어느 열인지는 account_detail에 '|'로 이어 적힌다
금액 문자열을 숫자로 바꾸는 규칙은 적재기(src/loaders/financials.py)가 parse_amount로 가져다 쓴다.
"""

from src.collectors.dart_client import get_json
from src.collectors.disclosure_list import ApiPage, make_request_key
from src.collectors.investment import REPORT_CODES

ENDPOINT = "fnlttSinglAcntAll.json"

# fs_div 값. 연결(CFS)은 자회사까지 합친 숫자, 별도(OFS)는 그 회사 하나의 숫자
FS_DIVS = {
    "CFS": "연결재무제표",
    "OFS": "별도재무제표",
}

# 응답 행의 칸. 적재기가 테이블 컬럼으로 그대로 쓴다 (0015 결정 2)
ACCOUNT_FIELDS = [
    "rcept_no",
    "reprt_code",
    "bsns_year",
    "corp_code",
    "sj_div",
    "sj_nm",
    "account_id",
    "account_nm",
    "account_detail",
    "thstrm_nm",
    "thstrm_amount",
    "frmtrm_nm",
    "frmtrm_amount",
    "bfefrmtrm_nm",
    "bfefrmtrm_amount",
    "ord",
    "currency",
]

# 재무제표 종류에 따라 있을 수도 없을 수도 있는 칸. 적재할 때는 .get()으로 읽는다
OPTIONAL_FIELDS = ["thstrm_add_amount"]

# 금액이 들어 있는 칸. 당기·전기·전전기
AMOUNT_FIELDS = ["thstrm_amount", "frmtrm_amount", "bfefrmtrm_amount"]


def fetch_financial_statements(api_key: str, corp_code: str, bsns_year: str, reprt_code: str, fs_div: str) -> ApiPage:
    """한 회사의 한 보고서에서 연결(CFS) 또는 별도(OFS) 재무제표 전체 계정을 가져온다. API 1건."""
    if reprt_code not in REPORT_CODES:
        raise ValueError(f"reprt_code는 {list(REPORT_CODES)} 중 하나여야 합니다: {reprt_code}")
    if fs_div not in FS_DIVS:
        raise ValueError(f"fs_div는 {list(FS_DIVS)} 중 하나여야 합니다: {fs_div}")
    params = {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code, "fs_div": fs_div}
    body = get_json(ENDPOINT, api_key, params)
    return ApiPage(ENDPOINT, make_request_key(params), body)


def parse_amount(value: str | None) -> int | None:
    """금액 문자열을 원 단위 정수로. 빈 문자열·None·'-'는 값이 없는 것(None)으로 본다.

    DART는 '43339918000000'처럼 숫자만 주지만, 다른 회사·연도에서 '1,234'나 '-5' 꼴이 올 수 있어
    쉼표와 공백은 지우고 음수 부호는 남긴다. 숫자가 아니면 ValueError를 내서 조용히 0이 되지 않게 한다.
    """
    if value is None:
        return None
    text = value.strip().replace(",", "")
    if text in ("", "-"):
        return None
    return int(text)
