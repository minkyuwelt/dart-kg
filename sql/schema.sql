-- dart-kg DuckDB 테이블 정의
--
-- src/loaders/duckdb_store.py의 connect()가 쓰기 연결을 열 때마다 실행한다.
-- 모두 IF NOT EXISTS라서 몇 번을 실행해도 결과가 같다.
-- 컬럼을 더할 때는 CREATE에 칸을 적고, 이미 만들어진 data/dartkg.duckdb를 위해 뷰 앞에
-- 칸을 더하는 ALTER 문(ADD COLUMN IF NOT EXISTS) 한 줄을 임시로 둔다. 노트북 DB에 칸이 들어간 것을
-- `PYTHONPATH=. python notebooks/schema_diff.py`로 확인한 뒤 그 ALTER 줄은 지운다 (2026-12-03에 그렇게 비웠다).

-- DART API 원본 응답 보관.
-- 정규화 규칙(아래 테이블 구조)을 바꿔도 API를 다시 호출하지 않고 여기서 다시 만들 수 있게 한다.
-- 같은 요청을 다시 보내면 최신 응답으로 덮어쓴다 (endpoint + request_key가 기본키).
CREATE TABLE IF NOT EXISTS raw_api_response (
    endpoint     VARCHAR     NOT NULL,  -- 예: 'list.json'
    request_key  VARCHAR     NOT NULL,  -- API 키를 뺀 요청 파라미터 (이름순 정렬된 쿼리 문자열)
    status       VARCHAR,               -- DART status ('000' 정상, '013' 데이터 없음)
    body         JSON        NOT NULL,
    fetched_at   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (endpoint, request_key)
);

-- 공시 대상 전체 회사 (corpCode.xml). 상장 여부와 관계없이 모두 넣는다.
-- Phase 2에서 최대주주·출자 대상의 회사명을 corp_code로 연결할 때 이 테이블을 쓴다.
-- corpCode.xml은 ZIP(XML)이라 raw_api_response에 넣지 않는다. 1건 호출로 언제든 다시 받을 수 있다.
CREATE TABLE IF NOT EXISTS corp (
    corp_code    VARCHAR     PRIMARY KEY,  -- 8자리 고유번호
    corp_name    VARCHAR     NOT NULL,
    stock_code   VARCHAR,                  -- 비상장사는 NULL. 상장폐지된 회사도 값이 남아 있을 수 있음
    modify_date  DATE,
    loaded_at    TIMESTAMPTZ NOT NULL
);

-- 공시 목록 (list.json). 공시 하나 = 행 하나.
CREATE TABLE IF NOT EXISTS disclosure (
    rcept_no     VARCHAR     PRIMARY KEY,  -- 접수번호 14자리. 앞 8자리는 날짜 모양이지만 접수일과 다를 수 있음(11%) → 날짜는 rcept_dt 사용
    corp_code    VARCHAR     NOT NULL,
    corp_name    VARCHAR,                  -- 공시 당시 회사명 (조인에는 쓰지 않는다)
    stock_code   VARCHAR,
    corp_cls     VARCHAR,                  -- Y 유가증권, K 코스닥, N 코넥스, E 기타
    report_nm    VARCHAR     NOT NULL,     -- 보고서명. 예: '사업보고서 (2025.12)'
    flr_nm       VARCHAR,                  -- 공시 제출인
    rcept_dt     DATE        NOT NULL,     -- 접수일
    rm           VARCHAR,                  -- 비고 (예: '유' 유가증권시장본부 소관, '정' 정정)
    loaded_at    TIMESTAMPTZ NOT NULL
);

-- 타법인 출자현황 (정기보고서 주요정보 otrCprInvstmntSttus.json).
-- raw_api_response에서 src/loaders/investments.py가 통째로 다시 만든다 (rebuild).
-- 출자 대상은 이름으로만 오므로 investee_corp_code는 이름 연결 결과이고, 실패하면 NULL.
CREATE TABLE IF NOT EXISTS investment (
    rcept_no                   VARCHAR     NOT NULL,  -- 출자 내역이 실린 정기보고서 접수번호
    row_seq                    INTEGER     NOT NULL,  -- 응답 안에서의 행 순서. 같은 회사가 취득 시점별로 여러 행일 수 있어 이름 대신 식별자로 씀
    investor_corp_code         VARCHAR     NOT NULL,  -- 출자한 회사
    bsns_year                  VARCHAR     NOT NULL,  -- 사업연도
    reprt_code                 VARCHAR     NOT NULL,  -- 11011 사업, 11012 반기, 11013 1분기, 11014 3분기
    inv_prm_raw                VARCHAR     NOT NULL,  -- 응답에 적힌 출자 대상 이름 그대로
    investee_name              VARCHAR     NOT NULL,  -- 정규화한 이름 (법인 표기·각주·주식 종류 제거)
    share_class                VARCHAR,               -- 보통주/우선주 (표시된 경우만)
    investee_corp_code         VARCHAR,               -- 연결된 corp_code. 실패하면 NULL
    resolve_method             VARCHAR     NOT NULL,  -- override / exact / hangul / ambiguous / not_found / override_unresolvable
    invstmnt_purps             VARCHAR,               -- 출자 목적
    frst_acqs_de               DATE,                  -- 최초 취득일
    trmend_blce_qy             BIGINT,                -- 기말 보유 주식 수
    trmend_blce_qota_rt        DOUBLE,                -- 기말 지분율(%)
    trmend_blce_acntbk_amount  BIGINT,                -- 기말 장부가액(원)
    stlm_dt                    DATE,                  -- 결산 기준일
    valid_from                 DATE,                  -- = stlm_dt (0005 스냅샷 체인. 최초 취득일은 frst_acqs_de)
    valid_to                   DATE,                  -- 같은 출자 회사의 다음 보고서 기준일 (닫기 단계)
    superseded_by              VARCHAR,               -- 같은 보고서의 최신 정정본 접수번호 (닫기 단계)
    loaded_at                  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (rcept_no, row_seq)
);

-- 수집 대상 회사 목록. src/loaders/targets.py가 investment 테이블에서 통째로 다시 만든다.
-- 범위 결정: docs/decisions/0002-target-scope.md (지주 4곳 + 직속 자회사)
CREATE TABLE IF NOT EXISTS target_corp (
    corp_code         VARCHAR     PRIMARY KEY,
    corp_name         VARCHAR     NOT NULL,
    role              VARCHAR     NOT NULL,  -- 'holding' 지주 / 'subsidiary' 직속 자회사
    parent_corp_code  VARCHAR,               -- 자회사의 지주 corp_code
    stake_pct         DOUBLE,                -- 지주의 기말 지분율(%)
    source_rcept_no   VARCHAR,               -- 근거가 된 지주 사업보고서 접수번호
    bsns_year         VARCHAR     NOT NULL,  -- 근거 사업연도
    loaded_at         TIMESTAMPTZ NOT NULL
);

-- ---------------------------------------------------------------------------
-- Phase 2 관계 테이블. 정기보고서 주요정보 API 원본에서 src/loaders/relations.py가 통째로 다시 만든다 (rebuild).
-- 시간 컬럼은 docs/decisions/0005-temporal-model.md의 이중 시간축:
--   valid_from / valid_to      사실이 참이었던 기간 (valid_to NULL = 아직 유효)
--   source_rcept_no / superseded_by  어느 공시로 알게 됐고, 어느 정정 공시가 대체했는가 (NULL = 대체되지 않음)
-- valid_to·superseded_by는 "닫기" 단계(src/loaders/temporal.py)가 rebuild 끝에 채운다.
--   valid_from = 보고서 기준일(stlm_dt), valid_to = 같은 회사의 다음 보고서 기준일 (스냅샷 체인)
--   superseded_by = 같은 보고서의 최신 정정본 접수번호. 조회할 때는 superseded_by IS NULL만 본다 (아래 *_current 뷰)
-- 주요정보 API는 보고서의 최신 정정본만 주므로, 백필한 과거 보고서는 정정본 하나만 있다.

-- 최대주주 현황 (hyslrSttus.json). 보고서 기준일(stlm_dt)에 참이었던 최대주주와 지분율.
CREATE TABLE IF NOT EXISTS major_shareholder (
    source_rcept_no             VARCHAR     NOT NULL,  -- 이 행을 뽑은 보고서 접수번호 (응답의 rcept_no)
    row_seq                     INTEGER     NOT NULL,  -- 응답 안 행 순서. 합계 행('계')은 제외
    corp_code                   VARCHAR     NOT NULL,  -- 보고서를 낸 회사
    bsns_year                   VARCHAR     NOT NULL,
    reprt_code                  VARCHAR     NOT NULL,  -- 11011 사업, 11012 반기, 11013 1분기, 11014 3분기
    nm                          VARCHAR     NOT NULL,  -- 주주 이름 그대로 (회사 또는 사람)
    relate                      VARCHAR,               -- 관계 (본인, 특수관계인 등)
    stock_knd                   VARCHAR,               -- 주식 종류
    holder_corp_code            VARCHAR,               -- 주주가 회사면 corp_code (Phase 1 이름 연결 규칙). 실패하면 NULL
    resolve_method              VARCHAR     NOT NULL,  -- override / exact / hangul / ambiguous / not_found
    bsis_posesn_stock_co        BIGINT,                -- 기초 주식 수
    bsis_posesn_stock_qota_rt   DOUBLE,                -- 기초 지분율(%)
    trmend_posesn_stock_co      BIGINT,                -- 기말 주식 수
    trmend_posesn_stock_qota_rt DOUBLE,                -- 기말 지분율(%)
    rm                          VARCHAR,
    stlm_dt                     DATE,                  -- 보고서 기준일
    valid_from                  DATE,                  -- = stlm_dt
    valid_to                    DATE,                  -- 같은 회사의 다음 보고서 기준일 (닫기 단계)
    superseded_by               VARCHAR,               -- 같은 보고서의 최신 정정본 접수번호 (닫기 단계)
    loaded_at                   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source_rcept_no, row_seq)
);

-- 최대주주 변동현황 (hyslrChgSttus.json). 변동일이 있어 사실 시간이 일 단위다.
-- 보고서마다 과거 변동이 누적되어 실리므로 기본키는 접수번호가 아니라 (회사, 변동일, 주주명)이고,
-- source_rcept_no는 그 변동을 처음 보고한 보고서다.
CREATE TABLE IF NOT EXISTS major_shareholder_change (
    corp_code          VARCHAR     NOT NULL,
    change_on          DATE        NOT NULL,  -- 변동일
    mxmm_shrholdr_nm   VARCHAR     NOT NULL,  -- 최대주주 이름 그대로
    posesn_stock_co    BIGINT,                -- 변동 후 주식 수
    qota_rt            DOUBLE,                -- 변동 후 지분율(%). 응답은 '9.97%'
    change_cause       VARCHAR,               -- 변동 원인
    rm                 VARCHAR,
    source_rcept_no    VARCHAR     NOT NULL,  -- 처음 보고한 보고서 접수번호
    bsns_year          VARCHAR     NOT NULL,  -- 그 보고서의 사업연도
    reprt_code         VARCHAR     NOT NULL,
    stlm_dt            DATE,
    valid_from         DATE        NOT NULL,  -- = change_on
    valid_to           DATE,                  -- 같은 회사의 다음 변동일 (닫기 단계)
    superseded_by      VARCHAR,
    loaded_at          TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (corp_code, change_on, mxmm_shrholdr_nm)
);

-- 임원 현황 (exctvSttus.json). 사람 식별자 person_id = 이름|생년월|성별 (docs/decisions/0006-person-identity.md).
-- 선임일 필드가 없어 tenure_start_on은 기준일에서 재직기간(월)을 뺀 근사값이다 (tenure_start_method에 표시).
CREATE TABLE IF NOT EXISTS executive (
    source_rcept_no       VARCHAR     NOT NULL,
    row_seq               INTEGER     NOT NULL,
    corp_code             VARCHAR     NOT NULL,
    bsns_year             VARCHAR     NOT NULL,
    reprt_code            VARCHAR     NOT NULL,
    nm                    VARCHAR     NOT NULL,  -- 이름
    sexdstn               VARCHAR,               -- 성별
    birth_ym              VARCHAR,               -- 생년월 'YYYY-MM' (응답은 '1961년 06월')
    ofcps                 VARCHAR,               -- 직위 (회장, 부문장, 사외이사 ...)
    rgist_exctv_at        VARCHAR,               -- 등기임원 여부 (사내이사, 사외이사, 기타비상무이사, 미등기)
    fte_at                VARCHAR,               -- 상근 여부
    chrg_job              VARCHAR,               -- 담당 업무 (줄바꿈 포함)
    main_career           VARCHAR,               -- 주요 경력 (줄바꿈 포함)
    mxmm_shrholdr_relate  VARCHAR,               -- 최대주주와의 관계
    hffc_pd_raw           VARCHAR,               -- 재직기간 원문 ('2년 \n1개월')
    hffc_months           INTEGER,               -- 재직기간(월)
    tenure_start_on       DATE,                  -- 선임 시점. 재직기간이 날짜 범위면 그 시작일(정확), 기간이면 stlm_dt - hffc_months (월 단위 근사). 못 구하면 NULL
    tenure_start_method   VARCHAR,               -- hffc_pd_range / stlm_dt_minus_hffc_pd / NULL
    tenure_end_on         DATE,                  -- 임기 만료일
    person_id             VARCHAR,               -- 이름|생년월|성별 (person 테이블)
    stlm_dt               DATE,                  -- 보고서 기준일
    valid_from            DATE,                  -- = stlm_dt
    valid_to              DATE,                  -- 다음 보고서 기준일. 다음 보고서에 없고 tenure_end_on이 더 이르면 그 날짜 (닫기 단계)
    superseded_by         VARCHAR,
    loaded_at             TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source_rcept_no, row_seq)
);

-- 지주 사업보고서 IX절 "회사와 계열회사간 임원 겸직 현황" 표 (결정 0014). 임원 표(executive)가 없는 자회사의 겸직 자리를 채운다.
-- 출처는 document_section.tables(원문 표)라 API 호출이 없다. 사람은 같은 지주 임원 표의 같은 이름으로 person_id를 잇는다 (0006 보강).
CREATE TABLE IF NOT EXISTS concurrent_position (
    source_rcept_no    VARCHAR     NOT NULL,  -- 지주 보고서 접수번호
    row_seq            INTEGER     NOT NULL,  -- 표 안 행 순서 (0부터)
    holding_corp_code  VARCHAR     NOT NULL,  -- 표를 낸 지주
    bsns_year          VARCHAR     NOT NULL,
    reprt_code         VARCHAR     NOT NULL,
    nm                 VARCHAR     NOT NULL,  -- 성명 그대로
    person_id          VARCHAR,               -- 지주 임원 표에서 같은 기준일에 유효한 같은 이름이 1명일 때만
    person_method      VARCHAR     NOT NULL,  -- holding_executive / not_found / ambiguous
    target_name        VARCHAR     NOT NULL,  -- 겸직 회사 이름 그대로
    target_corp_code   VARCHAR,               -- 이름 → corp_code (investments.resolve). 못 잇으면 NULL
    resolve_method     VARCHAR     NOT NULL,  -- exact / hangul / override / ambiguous / not_found
    ofcps              VARCHAR,               -- 겸직 직위 (직책·직위명·직위)
    appointed_raw      VARCHAR,               -- 선임시기·선임일·겸임일자 원문
    appointed_on       DATE,                  -- 날짜로 읽은 값. 월까지만 있으면 1일
    appointed_method   VARCHAR,               -- date / month / NULL
    fte_at             VARCHAR,               -- 상근 / 비상근 (비고·상근여부)
    is_officer         BOOLEAN  NOT NULL DEFAULT true,  -- 직책에 임원 낱말(이사·회장·사장·전무·상무·행장·감사·대표…)이 있나. 본부장·센터장·부장 행은 표에 남기되 그래프에 올리지 않는다 (0014 결정 4)
    stlm_dt            DATE     NOT NULL,     -- 보고서 결산월 말일 (표 머리의 기준일과 같다)
    valid_from         DATE     NOT NULL,     -- = stlm_dt
    valid_to           DATE,                  -- 같은 지주의 다음 스냅샷 기준일
    superseded_by      VARCHAR,
    loaded_at          TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (source_rcept_no, row_seq)
);

-- 사람. executive의 (이름, 생년월, 성별) 조합마다 한 행. 닫기 단계가 executive에서 다시 만든다 (결정 0006).
-- 같은 조합이 다른 사람일 가능성은 아주 낮지만 0이 아니다. 그 경우는 발견하면 수동 분리 규칙을 0006에 적는다.
CREATE TABLE IF NOT EXISTS person (
    person_id    VARCHAR     PRIMARY KEY,  -- '양종희|1961-06|남'
    nm           VARCHAR     NOT NULL,
    birth_ym     VARCHAR,                  -- 'YYYY-MM'. 없으면 person_id에 '?'
    sexdstn      VARCHAR,
    first_seen   DATE,                     -- 가장 이른 선임 시점(근사) 또는 보고서 기준일
    last_seen    DATE,                     -- 가장 늦은 valid_to 또는 보고서 기준일
    corp_count   INTEGER,                  -- 임원으로 나온 회사 수 (2 이상이면 겸직 후보)
    loaded_at    TIMESTAMPTZ NOT NULL
);

-- 정기보고서가 끊긴 구간. 닫기 단계가 공시 목록(disclosure)에서 다시 만든다 (0005 "정기보고서가 끊긴 회사").
-- 다음 정기보고서의 제출 기한이 지났는데 공시 목록에 없으면 한 줄. 이 구간에 걸친 관계 행을 expected_period로 닫는다.
-- next_period가 NULL이면 지금도 멈춘 상태, 값이 있으면 그 기준일 보고서부터 다시 냈다(중간 구멍).
-- expected_period는 관계가 끝난 날이 아니라 "그 뒤로는 공시로 알 수 없다"는 경계다. 화면·답에서 이 표로 구분해 말한다.
CREATE TABLE IF NOT EXISTS filing_gap (
    corp_code        VARCHAR     NOT NULL,
    last_period      DATE        NOT NULL,  -- 끊기기 전 마지막 정기보고서 기준일 (예: 분기보고서 (2024.03) → 2024-03-31)
    last_rcept_no    VARCHAR     NOT NULL,  -- 그 기준일의 가장 최근 보고서(정정본 포함) 접수번호
    last_report_nm   VARCHAR     NOT NULL,
    expected_period  DATE        NOT NULL,  -- 다음에 왔어야 할 보고서 기준일 = 걸친 행을 닫는 날
    deadline         DATE        NOT NULL,  -- 그 보고서의 제출 기한 (사업보고서 90일, 반기·분기 45일)
    next_period      DATE,                  -- 다시 낸 첫 정기보고서 기준일. NULL = 아직 멈춤
    checked_through  DATE        NOT NULL,  -- 판단에 쓴 공시 목록의 마지막 접수일
    loaded_at        TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (corp_code, last_period)
);

-- ---------------------------------------------------------------------------
-- Phase 3 공시 원문. ZIP 파일은 디스크(DOCUMENTS_PATH, 기본 data/documents/{rcept_no}.zip)에 두고
-- 여기에는 메타데이터만 적는다 (src/loaders/documents.py). 정정본은 접수번호가 다르므로 행도 따로다.
CREATE TABLE IF NOT EXISTS document (
    rcept_no      VARCHAR     PRIMARY KEY,  -- 공시 접수번호 (document.xml 요청 파라미터)
    corp_code     VARCHAR,                  -- disclosure에서 가져옴 (목록에 없으면 NULL)
    report_nm     VARCHAR,
    file_path     VARCHAR     NOT NULL,     -- 저장소 루트 기준 상대 경로 (루트 밖이면 절대 경로)
    file_size     BIGINT      NOT NULL,     -- ZIP 바이트 수
    sha256        VARCHAR     NOT NULL,     -- ZIP 해시. 다시 받았을 때 내용이 바뀌었는지 확인
    entry_count   INTEGER     NOT NULL,     -- ZIP 안 파일 수
    entries       JSON        NOT NULL,     -- [{name, size, encoding}] ZIP 안 파일 목록
    xml_encoding  VARCHAR,                  -- XML 선언의 encoding (여러 개면 쉼표로)
    fetched_at    TIMESTAMPTZ NOT NULL,
    status        VARCHAR     DEFAULT '000', -- DART 응답 status. '000' 정상, '014' 파일 없음 ([첨부정정]처럼 본문 원문이 없는 공시).
                                            -- 014인 행은 file_path가 빈 문자열이고, 백필이 다시 호출하지 않도록 기록만 남긴다
    message       VARCHAR                   -- DART 응답 message (status가 000이 아닐 때)
);

-- 원문 XML을 섹션(목차 항목) 단위로 풀어 놓은 것. src/loaders/document_parser.py가 ZIP에서 통째로 다시 만든다 (rebuild).
-- 조각(청킹)은 이 테이블만 읽는다. 표는 문장으로 펴지 않고 2차원 배열(JSON)로 둔다 — 펴는 방식은 청킹 실험(0007)의 변수.
CREATE TABLE IF NOT EXISTS document_section (
    rcept_no           VARCHAR  NOT NULL,
    file_name          VARCHAR  NOT NULL,  -- ZIP 안 파일 이름. 본문 {rcept_no}.xml, 첨부 {rcept_no}_{코드}.xml
    doc_kind           VARCHAR,            -- DOCUMENT-NAME의 ACODE (문서 종류 코드)
    doc_kind_name      VARCHAR,            -- 예: 사업보고서, 연결감사보고서
    section_id         INTEGER  NOT NULL,  -- 파일 안 등장 순서 (1부터)
    parent_section_id  INTEGER,
    depth              INTEGER  NOT NULL,  -- SECTION-n의 n. 표지 0. 섹션 태그 없는 제목은 감싸는 깊이+1
    atoc_id            VARCHAR,            -- 목차 번호 (유일하지 않음, 참고용)
    aid                VARCHAR,            -- 항목 코드 (예: CEO-CERT)
    assoc_note         VARCHAR,            -- 항목 코드 (예: D-0-1-1-0)
    title              VARCHAR  NOT NULL,
    path               VARCHAR  NOT NULL,  -- 'I. 회사의 개요 > 1. 회사의 개요'
    is_note            BOOLEAN  NOT NULL,  -- 재무제표 주석 아래인가
    explicit_section   BOOLEAN  NOT NULL,  -- SECTION 태그로 열린 섹션인가
    text               VARCHAR  NOT NULL,  -- 문단을 줄바꿈으로 이은 것 (빈 문단 제외)
    tables             JSON     NOT NULL,  -- [{caption, unit, header_rows, rows: [[...]]}]
    char_count         INTEGER  NOT NULL,
    table_count        INTEGER  NOT NULL,
    PRIMARY KEY (rcept_no, file_name, section_id)
);

-- 파일 단위 파싱 결과. 깨진 파일은 ok=false와 error로 남겨 실패율을 품질 검사로 본다 (100% 파싱이 목표가 아님).
CREATE TABLE IF NOT EXISTS document_parse (
    rcept_no       VARCHAR     NOT NULL,
    file_name      VARCHAR     NOT NULL,
    ok             BOOLEAN     NOT NULL,
    doc_kind       VARCHAR,
    doc_kind_name  VARCHAR,
    section_count  INTEGER,
    table_count    INTEGER,
    char_count     BIGINT,
    error          VARCHAR,
    parsed_at      TIMESTAMPTZ NOT NULL,
    parser         VARCHAR,                  -- 성공한 단계: etree / etree+escape / lxml (0007). 실패면 NULL
    PRIMARY KEY (rcept_no, file_name)
);

-- 조각(청킹). document_section에서 src/loaders/chunks.py가 전략별로 다시 만든다 (rebuild, 같은 전략·접수번호를 지우고 다시 넣음).
-- 전략(strategy)은 0008 실험 변수: fixed(섹션 무시 고정 분할) / section(섹션 단위, 표는 따로) / section_path(section + 꼬리표).
-- text는 사람이 읽는 본문, embed_text는 임베딩에 넣는 글(section_path만 앞에 "회사명 | 보고서 | 섹션 경로"가 붙음).
-- text_hash는 embed_text의 해시 — 재임베딩할 때 바뀐 조각만 다시 계산하기 위한 것 (6번 PR).
CREATE TABLE IF NOT EXISTS chunk (
    chunk_id      VARCHAR     NOT NULL,     -- '{strategy}:{rcept_no}:{file_name}:{seq}' (Neo4j 노드 키로도 쓴다)
    strategy      VARCHAR     NOT NULL,
    rcept_no      VARCHAR     NOT NULL,
    file_name     VARCHAR     NOT NULL,
    seq           INTEGER     NOT NULL,     -- 파일 안 조각 순서 (0부터)
    section_id    INTEGER     NOT NULL,     -- 조각이 시작하는 document_section.section_id
    corp_code     VARCHAR,
    corp_name     VARCHAR,                  -- 공시 당시 회사명 (표시용)
    report_nm     VARCHAR,                  -- 예: '사업보고서 (2025.12)'
    path          VARCHAR     NOT NULL,     -- 섹션 경로
    is_note       BOOLEAN     NOT NULL,     -- 재무제표 주석 아래인가 (실험에서 빼 볼 수 있게)
    kind          VARCHAR     NOT NULL,     -- 'text' | 'table'
    table_index   INTEGER,                  -- 표 조각이면 섹션 안 몇 번째 표인지 (0부터)
    text          VARCHAR     NOT NULL,
    embed_text    VARCHAR     NOT NULL,
    char_count    INTEGER     NOT NULL,
    text_hash     VARCHAR     NOT NULL,
    built_at      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (strategy, rcept_no, file_name, seq)
);

-- 조각 임베딩 (0009 실험). 모델마다 행이 따로 있고 옛 모델 행도 남는다 — Neo4j에는 채택한 모델 하나만 올린다.
-- text_hash는 임베딩할 때의 chunk.text_hash. 조각이 다시 만들어져 해시가 바뀐 것만 다시 계산한다 (멱등, 재실행 비용 최소).
-- vector는 가변 길이 FLOAT 목록. 검색은 list_cosine_similarity (DuckDB 안 전수 비교. 조각 4만 × 1024차원은 1초 안쪽).
CREATE TABLE IF NOT EXISTS chunk_embedding (
    chunk_id     VARCHAR     NOT NULL,
    model_name   VARCHAR     NOT NULL,     -- 설정 이름 (kure-v3 / kure-v1 / bge-m3), HF 모델 id는 src/rag/embedding.py
    text_hash    VARCHAR     NOT NULL,
    dim          INTEGER     NOT NULL,
    vector       FLOAT[]     NOT NULL,
    embedded_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (chunk_id, model_name)
);

-- 재무제표 계정 (단일회사 전체 재무제표 fnlttSinglAcntAll.json, 0015 결정 2). API 응답 한 행 = 표 한 행.
-- 값은 공시 그대로(원 단위) 두고, 문자열 금액만 정수(BIGINT)로 바꾼다. 빈 금액은 NULL.
-- rcept_no는 그 보고서의 최신 정정본 번호가 온다. 정정본은 새 행으로 들어오고, 같은 (corp_code, bsns_year, reprt_code, fs_div)에서
-- 가장 큰 rcept_no만 유효로 보는 일은 뷰 financial_account_current가 한다. 관계가 아니라 스냅샷 숫자라 valid_to·superseded_by는 두지 않는다.
-- src/loaders/financials.py가 적재하고, raw_api_response에서 통째로 다시 만들 수도 있다 (rebuild).
CREATE TABLE IF NOT EXISTS financial_account (
    rcept_no          VARCHAR     NOT NULL,  -- 보고서 접수번호 (최신 정정본)
    corp_code         VARCHAR     NOT NULL,
    bsns_year         VARCHAR     NOT NULL,  -- 사업연도
    reprt_code        VARCHAR     NOT NULL,  -- 11011 사업보고서 (1차 범위는 이것만)
    fs_div            VARCHAR     NOT NULL,  -- CFS 연결 / OFS 별도 (요청 파라미터. 응답 행에는 없어 요청에서 가져온다)
    row_seq           INTEGER     NOT NULL,  -- 응답 안에서의 행 순서(0부터). 자본변동표는 (sj_div, account_id, ord)가 열마다 반복돼 이것이 있어야 한 행이 정해진다
    sj_div            VARCHAR     NOT NULL,  -- BS 재무상태표, IS 손익계산서, CIS 포괄손익계산서, CF 현금흐름표, SCE 자본변동표
    sj_nm             VARCHAR,
    account_id        VARCHAR     NOT NULL,  -- ifrs-full_… / dart_… / '-표준계정코드 미사용-'. 비율 계산은 이 칸으로만
    account_nm        VARCHAR,               -- 회사가 적은 계정 이름 (사람이 읽는 용도)
    account_detail    VARCHAR,               -- 자본변동표는 열 이름이 '자본 [구성요소]|지배주주 지분|자본금' 꼴로 들어간다
    thstrm_nm         VARCHAR,               -- 당기 이름 (예: '제 21 기')
    thstrm_amount     BIGINT,                -- 당기 금액 (원)
    frmtrm_nm         VARCHAR,
    frmtrm_amount     BIGINT,                -- 전기 금액
    bfefrmtrm_nm      VARCHAR,
    bfefrmtrm_amount  BIGINT,                -- 전전기 금액
    ord               INTEGER     NOT NULL,  -- 공시의 표 안 행 번호. 자본변동표에서는 열이 달라도 같은 ord가 반복된다 (그래서 기본키가 아니다)
    currency          VARCHAR,
    stlm_dt           DATE        NOT NULL,  -- 결산 기준일 = bsns_year-12-31 (0005의 스냅샷 기준일)
    loaded_at         TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (rcept_no, fs_div, row_seq)
);

-- ---------------------------------------------------------------------------
-- 뷰. 표 뒤에 만든다 (CREATE OR REPLACE라 schema.sql을 다시 실행하면 최신 정의로 바뀐다).
-- 현재 상태 뷰: 아직 유효하고(valid_to NULL) 정정되지 않은(superseded_by NULL) 행만.
-- 시점 조회는 WHERE valid_from <= d AND (valid_to IS NULL OR valid_to > d) AND superseded_by IS NULL (README 참고)
CREATE OR REPLACE VIEW investment_current AS SELECT * FROM investment WHERE valid_to IS NULL AND superseded_by IS NULL;
CREATE OR REPLACE VIEW major_shareholder_current AS SELECT * FROM major_shareholder WHERE valid_to IS NULL AND superseded_by IS NULL;
CREATE OR REPLACE VIEW major_shareholder_change_current AS SELECT * FROM major_shareholder_change WHERE valid_to IS NULL AND superseded_by IS NULL;
CREATE OR REPLACE VIEW executive_current AS SELECT * FROM executive WHERE valid_to IS NULL AND superseded_by IS NULL;
-- 재무제표의 유효 행: 같은 (corp_code, bsns_year, reprt_code, fs_div)에서 가장 큰 rcept_no(최신 정정본)의 행만 (0015 결정 2)
CREATE OR REPLACE VIEW financial_account_current AS
SELECT * FROM financial_account
WHERE rcept_no = (
    SELECT max(f2.rcept_no) FROM financial_account f2
    WHERE f2.corp_code = financial_account.corp_code AND f2.bsns_year = financial_account.bsns_year
      AND f2.reprt_code = financial_account.reprt_code AND f2.fs_div = financial_account.fs_div
);

-- 재무 비율 (0015 결정 3). 저장하지 않고 financial_account_current에서 계산한다 → 공식을 고치면 schema.sql 재실행으로 바로 바뀐다.
-- 한 행 = (회사, 사업연도, 연결/별도). 사업보고서(11011)만.
-- 계정은 재무제표 종류(sj_div)를 함께 보고 읽는다. 같은 account_id가 자본변동표(SCE)·현금흐름표(CF)에도 있지만 뜻이 다르다.
--   자산총계 ifrs-full_Assets, 자본총계 ifrs-full_Equity  → BS(재무상태표)
--   당기순이익 ifrs-full_ProfitLoss, 지배주주 순이익 ifrs-full_ProfitLossAttributableToOwnersOfParent → CIS(포괄손익계산서), 없으면 IS(손익계산서)
-- 전년 값(평균·증가율의 분모): 전년 보고서가 표에 있으면 그 보고서의 당기 값, 없을 때만 올해 보고서의 전기(frmtrm) 칸 (0015 결정 2).
--   2021·2022 사업연도는 API가 013(자료 없음)이라(2026-12-03 백필) 2023년의 전년 값은 2023년 보고서의 전기 칸에서 온다 → prev_source로 표시
-- ROE 분자: 연결(CFS)이고 지배주주 순이익이 있으면 그것(지주 IR의 ROE 정의), 아니면 당기순이익 → roe_basis로 표시.
--   ROA·순이익 증가율은 당기순이익(ProfitLoss)으로 계산한다.
-- 분모가 0이거나 계정이 하나라도 없으면 NULL. 다른 계정으로 채우지 않는다(추측 금지).
-- 비율은 소수(0.0898 = 8.98%). 부채비율·BIS·NPL과 '건전/위험' 판정은 넣지 않는다 (0015 결정 3).
CREATE OR REPLACE VIEW financial_ratio AS
WITH acct AS (
    SELECT corp_code, bsns_year, fs_div, max(rcept_no) AS rcept_no, max(stlm_dt) AS stlm_dt,
        arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'BS' AND account_id = 'ifrs-full_Assets') AS assets,
        arg_min(frmtrm_amount, ord) FILTER (WHERE sj_div = 'BS' AND account_id = 'ifrs-full_Assets') AS assets_frmtrm,
        arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'BS' AND account_id = 'ifrs-full_Equity') AS equity,
        arg_min(frmtrm_amount, ord) FILTER (WHERE sj_div = 'BS' AND account_id = 'ifrs-full_Equity') AS equity_frmtrm,
        coalesce(arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'CIS' AND account_id = 'ifrs-full_ProfitLoss'),
                 arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'IS' AND account_id = 'ifrs-full_ProfitLoss')) AS net_income,
        coalesce(arg_min(frmtrm_amount, ord) FILTER (WHERE sj_div = 'CIS' AND account_id = 'ifrs-full_ProfitLoss'),
                 arg_min(frmtrm_amount, ord) FILTER (WHERE sj_div = 'IS' AND account_id = 'ifrs-full_ProfitLoss')) AS net_income_frmtrm,
        coalesce(arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'CIS' AND account_id = 'ifrs-full_ProfitLossAttributableToOwnersOfParent'),
                 arg_min(thstrm_amount, ord) FILTER (WHERE sj_div = 'IS' AND account_id = 'ifrs-full_ProfitLossAttributableToOwnersOfParent')) AS net_income_owners
    FROM financial_account_current
    WHERE reprt_code = '11011'
    GROUP BY corp_code, bsns_year, fs_div
), joined AS (
    SELECT a.*,
        p.rcept_no AS prev_rcept_no,
        CASE WHEN p.rcept_no IS NOT NULL THEN 'prev_report' ELSE 'frmtrm' END AS prev_source,
        CASE WHEN p.rcept_no IS NOT NULL THEN p.assets ELSE a.assets_frmtrm END AS assets_prev,
        CASE WHEN p.rcept_no IS NOT NULL THEN p.equity ELSE a.equity_frmtrm END AS equity_prev,
        CASE WHEN p.rcept_no IS NOT NULL THEN p.net_income ELSE a.net_income_frmtrm END AS net_income_prev
    FROM acct a
    LEFT JOIN acct p ON p.corp_code = a.corp_code AND p.fs_div = a.fs_div
                    AND CAST(p.bsns_year AS INTEGER) = CAST(a.bsns_year AS INTEGER) - 1
)
SELECT corp_code, bsns_year, fs_div, rcept_no, stlm_dt,
    assets, equity, net_income, net_income_owners,
    assets_prev, equity_prev, net_income_prev, prev_source, prev_rcept_no,
    CASE WHEN fs_div = 'CFS' AND net_income_owners IS NOT NULL THEN 'owners' ELSE 'total' END AS roe_basis,
    (CASE WHEN fs_div = 'CFS' AND net_income_owners IS NOT NULL THEN net_income_owners ELSE net_income END)
        / nullif((equity + equity_prev) / 2.0, 0) AS roe,
    net_income / nullif((assets + assets_prev) / 2.0, 0) AS roa,
    equity / nullif(assets::DOUBLE, 0) AS equity_ratio,
    (net_income - net_income_prev) / nullif(abs(net_income_prev)::DOUBLE, 0) AS net_income_growth,
    (assets - assets_prev) / nullif(assets_prev::DOUBLE, 0) AS asset_growth
FROM joined;
