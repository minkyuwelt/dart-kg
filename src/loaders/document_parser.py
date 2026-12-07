"""DART 공시 원문 XML → 섹션 트리 (Phase 3 파서).

역할은 "컴퓨터용 XML을 사람이 읽는 보고서 구조(목차 → 문단과 표)로 바꿔 놓는 것"까지다.
조각으로 자르지 않고(청킹의 일), 표를 문장으로 바꾸지 않고(청킹 실험의 변수), 내용을 해석하지 않는다.

2026-11-24 KB금융 2025 사업보고서(rcept_no 20260313001191)에서 확인한 DART XML(dart4.xsd) 구조:
- ZIP 안에 본문 `{rcept_no}.xml`과 첨부 `{rcept_no}_{코드}.xml`(연결감사보고서 등). 2023년 이후는 UTF-8,
  2022년 이전은 선언만 utf-8이고 바이트는 EUC-KR(CP949) → 파싱 전에 UTF-8로 바꾼다 (normalize_encoding)
- `DOCUMENT > DOCUMENT-NAME(ACODE=문서 종류) / COMPANY-NAME / SUMMARY / BODY`
- 섹션은 `SECTION-1 > SECTION-2 > SECTION-3`로 중첩. 각 섹션의 첫 `TITLE ATOC="Y"`가 제목.
  단, 제목 174개 중 섹션 태그는 69개뿐이다. 재무제표 주석처럼 섹션 태그 없이 `TITLE ATOC="Y"`만 이어지는 곳이 많아,
  그런 제목은 "감싸는 섹션 깊이 + 1"의 하위 섹션으로 연다
- `ATOCID`는 유일하지 않고 순서대로도 아니다(하위가 1부터 다시 시작) → 섹션 ID는 파일 안 등장 순서. ATOCID는 참고 컬럼
- `AID`(예: CEO-CERT), `AASSOCNOTE`(예: D-0-1-1-0)는 항목 표준 코드로 보여 그대로 저장
- 표: `TABLE-GROUP > TABLE > THEAD/TBODY > TR > TD|TH > TE(글자)`, `COL/COLGROUP`은 너비. 사업보고서 한 권에 표 4,809개.
  주석의 표는 `TR > TE`로 TE가 바로 칸이다. DART가 코드값으로 채우는 칸(날짜·주총 종류·상장여부·성별 등)은 `TR > TU`다
  (2026-11-24 raw: `<TU AUNIT="CHG_DT" AUNITVALUE="20240321">2024.03.21</TU>`) → 칸은 TR의 자식 TD/TH/TE/TU.
  `TU`가 TR 밖(TABLE-GROUP·TABLE 바로 아래)에 있으면 단위 표시 "(단위 : 백만원)"
- 무시: IMAGE/IMG/IMG-CAPTION, PGBRK, COL/COLGROUP. 그 밖의 모르는 태그는 안으로 들어가 글자만 모은다

파서는 세 단계다 (docs/decisions/0007-xml-parser.md). 2026-11-24 노트북에서 사업보고서 187건을 내장 파서만으로
돌렸을 때 파일 458개 중 436개(95%)가 실패했다. 원인은 XML 규칙을 어긴 그대로의 `<`와 `&`
(본문 `<P><당기말></P>`, 표 안 `S&P`)였다. DART 원문은 이름만 XML이고 실제로는 HTML처럼 느슨하다.
  1. etree         내장 xml.etree.ElementTree 그대로 (엄격)
  2. etree+escape  엔티티가 아닌 `&` → `&amp;`, 태그 이름이 될 수 없는 글자가 따라오는 `<` → `&lt;`로 바꾼 뒤 1
                   (`<당기말>`을 글자로 살린다. lxml 복구만 쓰면 모르는 태그로 보고 글자를 버릴 수 있다)
  3. lxml          lxml.etree의 recover 모드. 닫히지 않은 태그 등 전처리로 못 잡는 것
어느 단계에서 성공했는지를 document_parse.parser에 남겨 단계별 건수를 알 수 있게 한다 (인코딩을 바꿨으면 "+cp949").
글이 든 표 두 가지(칸 하나짜리 글상자, 머리행 없는 한 줄 한 칸 본문)는 표가 아니라 문단으로 넣는다 (0007).
"글자 → 트리"는 parse_tree() 한 함수다.

주석 소제목 (2026-12-03, 노트북 실측 KB금융 2024.12 사업보고서 20250314001704): 2025년 지주 보고서 5개만 주석 소제목이
`TITLE ATOC="Y"`이고, 나머지 130여 개 보고서는 소제목이 그냥 문단 `<P>1. 지배기업의 개요 및 보고주체 : 본문…</P>`,
`<P>2. 연결재무제표 작성기준 : </P>`, `<P>16. 리스 :(1) 리스 이용자…</P>`다. 그래서 주석 44개가 절 하나(최대 10만 자)로
뭉쳤다. → "주석" 절 안에서 `N. 제목 :` 모양 문단은 N이 앞 소제목 번호보다 크고 3 이내일 때 하위 절로 연다
(_Walker.add_paragraph). 콜론 뒤 글은 그 절의 첫 문단. 소제목이 앞 문장과 한 <P>에 붙어 있으면(SPAN 둘) 글 가운데서
찾아 앞 글은 현재 절에 남긴다. 콜론 없이 본문이 바로 붙은 소제목("1. 지배기업의 개요지배기업인 주식회사…", 국민카드·하나캐피탈·
신한 계열 전부)은 본문 첫 표식("(1)"·"가."·"지배기업인"·"당사는"…) 앞까지를 제목으로 어림한다 (split_fused_heading). 절 경계는
맞고 제목 글자가 조금 틀릴 수 있다.

정정신고 절 (2026-12-07): `[기재정정]` 보고서 첫 절 `정 정 신 고 (보고)`에 정정 후 글을 통째로 붙인 경우(케이비캐피탈 0642·0609, 주석 전체
73,543자)는 `(주N) 정정 전/후 …` 표식 문단마다 하위 절을 열어 `정 정 신 고 (보고) > (주2) 정정 후 3. 연결재무제표 주석 > 1. 일반사항`처럼
경로를 준다 (_Walker._amend_markers, AMEND_* 상수 설명). 그 아래 소제목은 위 주석 규칙이 그대로 나눈다.
"""

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

try:
    from lxml import etree as lxml_etree
except ImportError:  # 설치 안 됐으면 3단계를 건너뛴다
    lxml_etree = None

SECTION_RE = re.compile(r"^SECTION-(\d+)$")
IGNORED_TAGS = {"IMAGE", "IMG", "IMG-CAPTION", "PGBRK", "COL", "COLGROUP", "SUMMARY", "EXTRACTION", "FORMULA-VERSION"}
WS_RE = re.compile(r"\s+")

# "재무제표 주석" 아래 섹션은 양이 많아(제목의 절반 이상) 청킹 실험에서 포함/제외 변수가 된다.
# 두 모양을 잡는다 (2026-12-07, 노트북 실측 케이비캐피탈 2025.12 20260313001068):
#   1) 본문: "III. 재무에 관한 사항 > 3. 연결재무제표 주석" — 절 제목에 "재무제표 주석"이 붙어 있다
#   2) 첨부 감사보고서: "(첨부)연 결 재 무 제 표 > 주석 > ·1. 일반사항" — "주석"이 재무제표 절 바로 아래의 독립 절이다.
#      DART 첨부는 제목 글자를 띄어 쓰므로(감 사 보 고 서) 글자 사이 공백을 허용한다
NOTE_PATH_RE = re.compile(r"재\s*무\s*제\s*표(?:\s*주\s*석|[^>]*>\s*주\s*석\s*(?:>|$))")
# 주석 소제목 문단. `N. 제목 : 본문`(콜론 앞 60자 이내) 또는 콜론 없는 짧은 `N. 제목`(40자 이내). 연도("2024. 12.")는 \d{1,2}에 안 걸린다
# 소제목이 앞 문장과 한 <P>에 붙어 있기도 하다 (SPAN 둘: "…26.4%를 적용하여 측정함.14. 기타자산 :(1) …", 노트북 실측 119626행)
# → 글 가운데서도 찾는다(search). 제목은 숫자로 시작하지 않고, 번호 앞이 숫자나 "숫자."이면 날짜("2024. 4. 11일에 …(단위:백만원)")라 제외
NOTE_HEADING_COLON_RE = re.compile(r"(\d{1,2})\s*\.\s*([^\d\s:：][^:：]{0,59}?)\s*[:：]\s*")
NOTE_HEADING_SHORT_RE = re.compile(r"^(\d{1,2})\s*\.\s*([^\d\s:：][^:：]{0,39})$")
DATE_BEFORE_RE = re.compile(r"\d\s*\.?\s*$")  # 번호 바로 앞이 이런 모양이면 날짜의 일부
# 콜론 없이 제목과 본문이 붙은 소제목 (노트북 실측 2026-12-03: 국민카드 `<P>1. 지배기업의 개요지배기업인 주식회사 KB국민카드…`,
# 하나캐피탈 `<P>1. 일반사항하나캐피탈 주식회사…`, 신한카드 `1. 연결대상기업의 개요지배기업인…` — DART 원문이 줄바꿈을 잃었다).
# 제목 끝은 본문이 시작되는 표식으로 어림한다: 구조 기호가 먼저("(1)", "가.", "1)", "2-1"), 없으면 본문 첫 낱말, 그것도 없으면 30자
NOTE_FUSED_RE = re.compile(r"^(\d{1,2})\s*\.\s*([^\d\s:：].*)$", re.S)
BODY_STRUCTURE_RE = re.compile(r"\(1\)|(?<!\d)1\)|가\.|\d-\d")
# `회사의`는 제목에도 흔히 들어가서(`연결회사의 개요`, `지배회사의 개요`, `관계회사의 현황`) 그 앞 낱말이 연결·지배·종속·관계·당이 아닐 때만 본문 첫 낱말로 본다
# (노트북 실측 2026-12-07, 케이비캐피탈 0642: `6. 영업부문회사의 보고부문은 …`, `5. 금융상품의 공정가치 측정공정가치란 합리적인 …`)
BODY_WORD_RE = re.compile(r"지배기업인|지배회사인|당사는|당사의|당사와|당행은|당행의|회사는|연결실체는|연결실체의|연결회사는|연결회사의|주식회사|당기말|당기 및|당기와|"
                          r"보고기간종료일|보고기간 말|다음과 같|다음은 |이하 |공정가치란|(?<!연결)(?<!지배)(?<!종속)(?<!관계)(?<!당)회사의")
FUSED_TITLE_MAX = 30
# 짧은 소제목(40자 이내)도 본문 첫 문장이 붙어 있을 수 있다 — 노트북 실측 2026-12-07: 175개 보고서 2,924절, 대부분 본문 주석.
# `<P><SPAN USERMARK="B">17. 차입부채</SPAN>당기말 및 전기말 현재 차입부채의 내용은 다음과 같습니다.</P>`처럼 굵은 소제목 뒤에
# 문장이 같은 문단에 있고 전체가 40자 이내여서 SHORT 규칙이 통째로 제목으로 삼았다(문장은 글에서 사라짐). 표식 뒤가 문장으로
# 끝나면(마침표·"다") 거기서 나눈다. "3. 종속기업 (이하 '연결회사')"처럼 표식이 있어도 문장이 아니면 제목 그대로
SENTENCE_END_RE = re.compile(r"[.。다]\s*$")
NOTE_HEADING_GAP = 3  # 앞 소제목 번호와의 허용 간격 (SPAN에 든 소제목을 놓쳐도 다음 것부터 이어 간다)
# 정정신고 절 (2026-12-07, 노트북 실측 케이비캐피탈 20260317000642·0609): `정 정 신 고 (보고)` 절의 정정사항 표 한 행이
# `III. 재무에 관한 사항 3. 연결재무제표주석 | - | 주석 내용 누락 | (주1) 정정 전 | (주2) 정정 후`이고, 표 뒤에 문단
# `(주1) 정정 전 3. 연결재무제표 주석 (주2) 정정 후 3. 연결재무제표 주석`과 주석 전체(문단 450개·표 300개)가 이어진다.
# 소제목 규칙은 절 제목에 "주석"이 있을 때만 켜지므로 전부 한 절(73,543자)이 됐다. → `(주N) 정정 전/후 …` 표식마다 하위 절을 열면
# 제목에 "주석"이 들어가 소제목 규칙이 그대로 이어진다. 한 문단에 표식이 둘이면 뒤따르는 글은 마지막 표식의 절로 간다(앞 것은 빈 절로 남아
# "정정 전: 없음"을 뜻한다). `(주4) 정정 후`처럼 표식 뒤에 대상이 없으면 바로 다음 짧은 문단(`5. 재무제표 주석`)을 제목에 붙인다.
# 나머지 정정본 58개는 표식이 표 칸 안에만 있어 문단으로 나오지 않는다 (바뀌지 않음)
AMEND_SECTION_RE = re.compile(r"정\s*정\s*신\s*고")
AMEND_MARKER_RE = re.compile(r"\(\s*주\s*\d{1,2}\s*\)\s*정\s*정\s*[전후]")
AMEND_TITLE_MAX = 40  # 표식 뒤 대상이 없을 때 제목에 붙일 다음 문단의 최대 길이


@dataclass
class Table:
    caption: str | None
    unit: str | None
    header_rows: int          # 앞에서 몇 행이 열 이름(THEAD)인가
    rows: list[list[str]]     # 2차원 배열. 병합 셀은 값을 복제해 채움

    def to_dict(self) -> dict:
        return {"caption": self.caption, "unit": self.unit, "header_rows": self.header_rows, "rows": self.rows}


@dataclass
class Section:
    section_id: int           # 파일 안 등장 순서 (1부터)
    depth: int                # SECTION-n의 n. 표지는 0, 섹션 태그 없는 제목은 감싸는 깊이 + 1
    title: str
    path: str                 # 상위 제목을 ' > '로 이은 경로
    parent_section_id: int | None
    atoc_id: str | None
    aid: str | None
    assoc_note: str | None
    explicit: bool            # SECTION 태그로 열렸는가 (False = TITLE만으로 연 하위 섹션)
    paragraphs: list[str] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    note_no: int | None = None  # 주석 소제목 문단 규칙으로 연 절이면 그 번호 (다음 소제목의 번호 검사에 쓴다)

    @property
    def text(self) -> str:
        return "\n".join(self.paragraphs)

    @property
    def is_note(self) -> bool:
        return bool(NOTE_PATH_RE.search(self.path))


@dataclass
class ParsedFile:
    file_name: str
    doc_kind: str | None       # DOCUMENT-NAME의 ACODE (예: 00761)
    doc_kind_name: str | None  # DOCUMENT-NAME 글자 (예: 연결감사보고서)
    company_name: str | None
    sections: list[Section]
    parser: str = "etree"      # 어느 단계에서 파싱됐나: etree / etree+escape / lxml


# 엔티티(&amp; &#60; &#x3C;)가 아닌 `&`
STRAY_AMP_RE = re.compile(rb"&(?!(?:[A-Za-z][A-Za-z0-9]*|#\d+|#x[0-9A-Fa-f]+);)")
# 이름 엔티티. XML이 아는 것은 다섯 개뿐이고, DART 2022년 이전 원문은 줄바꿈을 `&cr;`로 쓴다 (why-lxml 3차: 76개 파일 전부)
NAMED_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]*);")
XML_ENTITIES = {b"amp", b"lt", b"gt", b"quot", b"apos"}


def _fix_entity(m: re.Match) -> bytes:
    name = m.group(1)
    if name in XML_ENTITIES:
        return m.group(0)
    if name.lower() == b"cr":  # 줄바꿈. 글자 정리에서 공백 하나로 합쳐진다
        return b" "
    return b"&amp;" + name + b";"  # 그 밖의 모르는 엔티티는 글자 그대로 남긴다 (예: &nbsp; → "&nbsp;")
# 진짜 태그(`<NAME ` `<NAME>` `<NAME/>` `</NAME>` `<!` `<?`)가 아닌 `<`. 예: `<당기말>`, `< 10%`,
# 그리고 영문 뒤에 한글이 붙은 `<NICE신용평가>` `<KB금융지주>` (2026-11-24 why-lxml: 22개 파일). 태그 이름은 ASCII만이라
# 이름 뒤에 `>`·`/`·"공백 + 속성 이름"이 오지 않으면 글자로 본다 (한글은 바이트가 0x80 이상이어서 영문 범위에 걸리지 않음)
# 3차(why-lxml 20개): `<upside 시나리오>`는 이름 뒤에 공백이 와서 태그로 보였다. 공백 뒤에는 속성 이름(영문)이나 `>` `/`가 와야 태그다
STRAY_LT_RE = re.compile(rb"<(?![A-Za-z_][A-Za-z0-9_\-.:]*(?:\s+[A-Za-z_]|\s*/?>|\s*$)|/[A-Za-z_][A-Za-z0-9_\-.:]*\s*>|[!?])", re.MULTILINE)
# 속성값 안의 따옴표. 예: ENG="" KB Insurance Co., Ltd "" (2026-11-24 KB 사업보고서 143,619번째 줄).
# 값의 끝은 "따옴표 뒤에 태그 끝(> />) 또는 다음 속성(NAME=")이 오는 자리"로 본다. 그 전의 따옴표는 값의 일부다.
ATTR_VALUE_RE = re.compile(rb'(\s[A-Za-z_][A-Za-z0-9_\-]*=)"((?:[^<>"]|"(?!\s*(?:/?>|[A-Za-z_][A-Za-z0-9_\-]*=")))*)"')


def _fix_attr_quotes(m: re.Match) -> bytes:
    name, value = m.group(1), m.group(2)
    return name + b'"' + value.replace(b'"', b"&quot;") + b'"' if b'"' in value else m.group(0)


def escape_stray(data: bytes) -> bytes:
    """XML 규칙을 어긴 그대로의 `&`, `<`, 모르는 엔티티(`&cr;`), 속성값 안 따옴표를 고친다. 정상 파일은 그대로다."""
    data = STRAY_LT_RE.sub(b"&lt;", NAMED_ENTITY_RE.sub(_fix_entity, STRAY_AMP_RE.sub(b"&amp;", data)))
    return ATTR_VALUE_RE.sub(_fix_attr_quotes, data)


XML_DECL_ENCODING_RE = re.compile(rb"""(<\?xml[^>]*encoding=["'])([A-Za-z0-9_\-]+)(["'])""")


def normalize_encoding(data: bytes) -> tuple[bytes, bool]:
    """UTF-8이 아닌 원문(2022년 이전 사업보고서는 EUC-KR/CP949)을 UTF-8로 바꾼다. 돌려주는 값: (바이트, 바꿨는가).

    내장 파서(expat)는 다중 바이트 인코딩 중 UTF-8·UTF-16만 읽는다. 선언이 utf-8인데 바이트가 CP949인 파일도 있어
    선언을 믿지 않고 바이트를 직접 확인한다. UTF-8로 읽히면 그대로 둔다 (선언만 utf-8로 맞춤).
    2026-11-24 why-lxml: lxml로 간 120개 중 98개가 이 경우였다 (`<DOCUMENT-NAME>` 회사명부터 깨짐).
    """
    try:
        data.decode("utf-8")
        changed = False
    except UnicodeDecodeError:
        text = data.decode("cp949", errors="replace")  # CP949는 EUC-KR의 상위 집합
        data = text.encode("utf-8")
        changed = True
    return XML_DECL_ENCODING_RE.sub(rb"\1utf-8\3", data, count=1), changed


def parse_tree(data: bytes) -> tuple[ET.Element, str]:
    """바이트 → (요소 트리, 성공한 단계). 단계는 모듈 설명 참고. 셋 다 실패하면 마지막 예외를 올린다.

    인코딩 변환은 단계 앞에서 한 번 하고, 변환했으면 단계 이름 뒤에 "+cp949"를 붙인다 (예: etree+escape+cp949).
    """
    data, transcoded = normalize_encoding(data)
    suffix = "+cp949" if transcoded else ""
    try:
        return ET.fromstring(data), "etree" + suffix
    except ET.ParseError as first:
        try:
            return ET.fromstring(escape_stray(data)), "etree+escape" + suffix
        except ET.ParseError as second:
            if lxml_etree is None:
                raise second from first
            parser = lxml_etree.XMLParser(recover=True, huge_tree=True)
            root = lxml_etree.fromstring(escape_stray(data), parser)
            if root is None:
                raise second from first
            return root, "lxml" + suffix


def explain_failure(data: bytes) -> tuple[str, int, str] | None:
    """2단계(전처리 + 내장 파서)가 왜 실패하는지. 돌려주는 값: (오류 종류, 줄 번호, 그 줄의 문제 지점 앞뒤 글자).

    3단계(lxml)로 간 파일의 원인을 모아 전처리 규칙을 추가하는 데 쓴다 (0007 "다시 판단할 조건").
    2단계가 성공하면 None.
    """
    fixed = escape_stray(normalize_encoding(data)[0])
    try:
        ET.fromstring(fixed)
        return None
    except ET.ParseError as e:
        lineno, col = e.position
        kind = re.sub(r":\s*line \d+, column \d+$", "", str(e))
        lines = fixed.split(b"\n")
        line = lines[lineno - 1] if 0 < lineno <= len(lines) else b""
        # 열 번호는 글자 기준, 줄은 바이트. 한글이 섞이면 어긋나므로 글자로 바꾼 뒤 자른다
        text = line.decode("utf-8", errors="replace")
        snippet = text[max(0, col - 60):col + 60]
        return kind, lineno, snippet


def clean_text(elem: ET.Element) -> str:
    """요소 안 모든 글자를 모아 공백을 하나로 줄인다. 서식 태그(SPAN, TE 등)는 벗겨진다."""
    return WS_RE.sub(" ", "".join(elem.itertext())).strip()


# 표의 칸. 머리 칸은 TH, 몸통 칸은 TD 안에 TE가 있는 꼴이 보통이지만, 재무제표 주석의 표는 TR 바로 아래 TE가 칸이다
# (2026-11-24 raw: `<TR><TE ENG="..." COLSPAN="2">사용이 제한된 예치금의 내역</TE></TR>`). 그래서 3차까지 주석 표의
# 숫자 행이 모두 빠져 "숫자 칸 비율 0.0"이었다.
# TU도 TR 바로 아래 있으면 칸이다. DART가 코드값(AUNIT/AUNITVALUE)으로 채우는 날짜·주총 종류·상장여부·성별 칸이 이 꼴이라,
# 4차까지 임원 표(성별·출생년월·등기임원여부)와 타법인출자 표(상장여부·최초취득일자)의 그 칸들이 빠져 열이 밀렸다
# (2026-11-24 평가 세트 검토에서 발견, raw로 확인). TR 밖의 TU는 단위 표시다 (`_table_unit`)
CELL_TAGS = {"TD", "TH", "TE", "TU"}


def parse_table(table: ET.Element, caption: str | None, unit: str | None) -> Table:
    """TABLE → 2차원 배열. THEAD 행 수를 header_rows로. COLSPAN/ROWSPAN은 값 복제. 칸은 TR의 자식 TD/TH/TE."""
    header_rows = 0
    row_elems: list[tuple[ET.Element, bool]] = []
    for child in table:
        if child.tag == "THEAD":
            row_elems += [(tr, True) for tr in child.iter("TR")]
        elif child.tag in ("TBODY", "TFOOT"):
            row_elems += [(tr, False) for tr in child.iter("TR")]
        elif child.tag == "TR":
            row_elems.append((child, False))
        elif child.tag == "TU" and unit is None:
            unit = clean_text(child) or None
    if unit is None:
        unit = _table_unit(table)

    grid: list[list[str]] = []
    pending: dict[tuple[int, int], str] = {}  # (row, col) → ROWSPAN으로 내려온 값
    for r, (tr, is_header) in enumerate(row_elems):
        row: list[str] = []
        c = 0
        cells = [td for td in tr if isinstance(td.tag, str) and td.tag in CELL_TAGS]
        for td in cells:
            while (r, c) in pending:
                row.append(pending.pop((r, c)))
                c += 1
            value = clean_text(td)
            colspan = _span(td, "COLSPAN")
            rowspan = _span(td, "ROWSPAN")
            for dc in range(colspan):
                row.append(value)
                for dr in range(1, rowspan):
                    pending[(r + dr, c + dc)] = value
            c += colspan
        while (r, c) in pending:
            row.append(pending.pop((r, c)))
            c += 1
        if is_header:
            header_rows += 1
        grid.append(row)
    return Table(caption=caption, unit=unit, header_rows=header_rows, rows=grid)


def _table_unit(table: ET.Element) -> str | None:
    """표 안에서 단위 표시 TU를 찾는다. TR 안의 TU는 칸이므로 제외한다 (안 그러면 "2024.03.21"이 단위가 된다)."""
    in_row = {id(tu) for tr in table.iter("TR") for tu in tr.iter("TU")}
    for tu in table.iter("TU"):
        if id(tu) not in in_row:
            text = clean_text(tu)
            if text:
                return text
    return None


def _span(td: ET.Element, attr: str) -> int:
    try:
        return max(1, int(td.get(attr) or 1))
    except ValueError:
        return 1


class _Walker:
    """BODY를 문서 순서로 걸으며 섹션을 열고 닫는다."""

    def __init__(self):
        self.sections: list[Section] = []
        self.stack: list[Section] = []
        self.amend_pending: Section | None = None  # 대상 없이 열린 `(주N) 정정 후` 절 — 다음 짧은 문단을 제목에 붙인다

    def current(self) -> Section:
        if not self.stack:
            self.open(0, "(표지)", None, None, None, explicit=True)
        return self.stack[-1]

    def explicit_depth(self) -> int:
        for s in reversed(self.stack):
            if s.explicit:
                return s.depth
        return 0

    def open(self, depth: int, title: str, atoc_id, aid, assoc_note, explicit: bool) -> Section:
        while self.stack and self.stack[-1].depth >= depth:
            self.stack.pop()
        parent = self.stack[-1] if self.stack else None
        path = f"{parent.path} > {title}" if parent and parent.depth > 0 else title
        section = Section(len(self.sections) + 1, depth, title, path, parent.section_id if parent else None,
                          atoc_id, aid, assoc_note, explicit)
        self.sections.append(section)
        self.stack.append(section)
        return section

    def add_paragraph(self, text: str) -> None:
        """문단을 현재 절에 넣는다. 단, "주석" 절 바로 아래의 `N. 제목 :` 문단은 소제목이라 하위 절을 연다 (모듈 설명 참조)."""
        if self._amend_markers(text):
            return
        pending, self.amend_pending = self.amend_pending, None
        if pending is not None and pending is self.current() and len(text) <= AMEND_TITLE_MAX:
            pending.title = f"{pending.title} {text}"
            pending.path = f"{pending.path} {text}"
            return
        heading = self._note_heading(text)
        if heading is None:
            self.current().paragraphs.append(text)
            return
        before, number, title, rest = heading
        if before:
            self.current().paragraphs.append(before)
        root = self.current() if self.current().note_no is None else self.stack[-2]
        section = self.open(root.depth + 1, title, None, None, None, explicit=False)
        section.note_no = number
        if rest:
            section.paragraphs.append(rest)

    def _amend_markers(self, text: str) -> bool:
        """정정신고 절 안의 `(주N) 정정 전/후 …` 표식 문단이면 표식마다 그 절 바로 아래에 하위 절을 열고 True (모듈 상수 설명 참조).
        표식 앞 글은 현재 절에 남고, 뒤따르는 문단·표는 마지막 표식의 절로 간다."""
        markers = list(AMEND_MARKER_RE.finditer(text))
        if not markers:
            return False
        root = next((s for s in reversed(self.stack) if AMEND_SECTION_RE.search(s.title)), None)
        if root is None:
            return False
        before = text[: markers[0].start()].strip()
        if before:
            self.current().paragraphs.append(before)
        section = None
        for i, m in enumerate(markers):
            end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
            section = self.open(root.depth + 1, text[m.start():end].strip(), None, None, None, explicit=False)
            self.amend_pending = section if not text[m.end():end].strip() else None
        return True

    def _note_heading(self, text: str) -> tuple[str, int, str, str] | None:
        """현재 절이 주석 뿌리("…주석" 제목의 절)거나 이 규칙으로 연 소제목 절일 때만, 다음 번호의 소제목을 찾아
        (소제목 앞 글, 번호, 제목, 콜론 뒤 글)을 준다. 소제목 앞 글은 현재 절에 남는다."""
        current = self.current()
        if current.note_no is not None:
            prev = current.note_no
        elif "주석" in current.title:
            prev = 0
        else:
            return None

        def next_number(m: re.Match) -> bool:
            return prev < int(m.group(1)) <= prev + NOTE_HEADING_GAP

        m = NOTE_HEADING_SHORT_RE.match(text)
        if m and next_number(m):
            body = m.group(2)
            cut = fused_cut(body)
            if cut is not None and SENTENCE_END_RE.search(body[cut:]):   # 짧아도 문장이 붙어 있으면 나눈다 (2026-12-07)
                return "", int(m.group(1)), f"{m.group(1)}. {body[:cut].strip()}", body[cut:].strip()
            return "", int(m.group(1)), f"{m.group(1)}. {body.strip()}", ""
        for m in NOTE_HEADING_COLON_RE.finditer(text):
            if not next_number(m) or DATE_BEFORE_RE.search(text[:m.start()]):
                continue
            return text[:m.start()].strip(), int(m.group(1)), f"{m.group(1)}. {m.group(2).strip()}", text[m.end():].strip()
        m = NOTE_FUSED_RE.match(text)
        if m and next_number(m):
            title, rest = split_fused_heading(m.group(2))
            return "", int(m.group(1)), f"{m.group(1)}. {title}", rest
        return None

    def walk(self, elem: ET.Element, caption: str | None = None, unit: str | None = None) -> None:
        for child in elem:
            tag = child.tag
            if not isinstance(tag, str) or tag in IGNORED_TAGS:  # lxml은 주석·처리 지시도 자식으로 준다
                continue
            m = SECTION_RE.match(tag)
            if m:
                depth = int(m.group(1))
                title_el = next((t for t in child if t.tag == "TITLE"), None)
                title = clean_text(title_el) if title_el is not None else "(제목 없음)"
                self.open(depth, title, _attr(title_el, "ATOCID"), child.get("AID") or _attr(title_el, "AID"),
                          _attr(title_el, "AASSOCNOTE") or child.get("AASSOCNOTE"), explicit=True)
                self.walk(_without(child, title_el))
                while self.stack and self.stack[-1].depth >= depth:
                    self.stack.pop()
            elif tag in ("TITLE", "COVER-TITLE") and child.get("ATOC") == "Y":
                title = clean_text(child)
                if tag == "COVER-TITLE" and len(self.sections) <= 1 and (not self.stack or self.stack[-1].depth == 0):
                    # 표지 제목. 표지 문단이 먼저 나와 "(표지)" 섹션이 이미 열려 있으면 그 제목을 바꾼다
                    cover = self.current()
                    cover.title = cover.path = title
                    cover.atoc_id, cover.aid, cover.assoc_note = child.get("ATOCID"), child.get("AID"), child.get("AASSOCNOTE")
                else:
                    self.open(self.explicit_depth() + 1, title, child.get("ATOCID"), child.get("AID"),
                              child.get("AASSOCNOTE"), explicit=False)
            elif tag == "TITLE":  # 목차에 없는 소제목(ATOC="N")은 문단으로, 표 캡션 후보로
                text = clean_text(child)
                if text:
                    self.add_paragraph(text)
                    caption = text
            elif tag == "P":
                text = clean_text(child)
                if text:
                    self.add_paragraph(text)
            elif tag == "TU":
                unit = clean_text(child) or unit
            elif tag == "TABLE-GROUP":
                self.walk(child, caption, unit)
            elif tag == "TABLE":
                cells = [td for tr in child.iter("TR") for td in tr if isinstance(td.tag, str) and td.tag in CELL_TAGS]
                if len(cells) <= 1:
                    # 칸이 하나뿐인 표는 표가 아니라 글상자다. DART는 재무제표 주석 본문을 이렇게 쓴다
                    # (2026-11-24 확인: "1. 지배기업의 개요" 본문 전체가 TD 하나 안에 있었음). 문단으로 취급한다
                    for text in _box_paragraphs(cells[0]) if cells else []:
                        self.add_paragraph(text)
                else:
                    table = parse_table(child, caption, unit)
                    if is_prose_table(table):
                        for text in prose_rows(table):
                            self.add_paragraph(text)
                    else:
                        self.current().tables.append(table)
                caption = None
            else:
                self.walk(child, caption, unit)


def fused_cut(body: str) -> int | None:
    """제목에 본문이 붙어 있을 때 본문이 시작되는 자리. 표식(구조 기호 → 본문 첫 낱말)을 제목 2자 뒤부터 FUSED_TITLE_MAX*2자 안에서 찾고, 없으면 None."""
    window = body[: FUSED_TITLE_MAX * 2]
    for pattern in (BODY_STRUCTURE_RE, BODY_WORD_RE):
        m = pattern.search(window, 2)
        if m:
            return m.start()
    return None


def split_fused_heading(body: str) -> tuple[str, str]:
    """콜론 없이 본문이 바로 붙은 소제목에서 (제목, 본문)을 어림한다. 표식이 없으면 FUSED_TITLE_MAX자에서 자른다."""
    cut = fused_cut(body)
    if cut is None:
        cut = min(FUSED_TITLE_MAX, len(body))
    return body[:cut].strip(), body[cut:].strip()


# 숫자와 기호만 있는 칸 (금액, 비율, 증감 표시). 글이 든 표를 가려낼 때 "숫자 칸"으로 센다. 숫자가 하나는 있어야 하므로
# 글머리 기호만 있는 칸("―")은 숫자 칸이 아니다
NUMERIC_CELL_RE = re.compile(r"^(?=.*\d)[\d\s,.\-+()%△▲▽▼―–—:/]*$")


def is_prose_table(table: Table) -> bool:
    """표가 아니라 '한 줄에 한 칸'으로 쓴 본문인가.

    DART는 재무제표 주석 본문("3. 중요한 회계정책" 등)을 머리행 없는 2~3열 표에 한 문장씩 넣는다
    (2026-11-24 KB 사업보고서: 49행 × 3열, 첫 열은 "―" 글머리). 기준: 머리행 0, 열 3개 이하, 글자 칸의
    평균 길이 15자 이상, 숫자 칸 비율 20% 이하. 머리행이 있거나 숫자가 많은 표(재무 데이터)는 표로 남는다.
    """
    if table.header_rows or not table.rows or max(len(r) for r in table.rows) > 3:
        return False
    st = table_stats(table)  # 계산은 table_stats 한 곳에, 여기는 기준만
    return st["cells"] > 0 and st["numeric_ratio"] <= 0.2 and st["avg_len"] >= 15


def table_stats(table: Table) -> dict:
    """글-표 판별에 쓰는 수치. is_prose_table이 이것으로 판정하고, section CLI가 표마다 출력해 기준(15자, 20%)이 맞는지 눈으로 본다."""
    cells = [c for r in table.rows for c in dict.fromkeys(r) if c]  # 병합으로 복제된 칸은 한 번만
    numeric = sum(1 for c in cells if NUMERIC_CELL_RE.match(c))
    return {"cells": len(cells), "avg_len": round(sum(map(len, cells)) / len(cells), 1) if cells else 0.0,
            "numeric_ratio": round(numeric / len(cells), 2) if cells else 0.0}


def prose_rows(table: Table) -> list[str]:
    """글이 든 표의 한 행을 문단 하나로. 칸은 공백으로 잇고, 병합으로 복제된 같은 값은 한 번만 쓴다."""
    out = []
    for row in table.rows:
        text = " ".join(c for c in dict.fromkeys(row) if c)
        if text:
            out.append(text)
    return out


def _box_paragraphs(cell: ET.Element) -> list[str]:
    """글상자(칸 하나짜리 표)의 칸 안 글자를 문단 목록으로. P가 있으면 P 단위로, 없으면 통째로 하나."""
    ps = [clean_text(p) for p in cell.iter("P")]
    ps = [p for p in ps if p]
    if ps:
        return ps
    text = clean_text(cell)
    return [text] if text else []


def _attr(elem: ET.Element | None, name: str) -> str | None:
    return elem.get(name) if elem is not None else None


def _without(elem: ET.Element, skip: ET.Element | None) -> list[ET.Element]:
    return [c for c in elem if c is not skip]


def parse_document_xml(file_name: str, data: bytes) -> ParsedFile:
    """원문 XML 한 파일 → ParsedFile. 깨진 XML이면 xml.etree.ElementTree.ParseError가 올라온다."""
    root, method = parse_tree(data)
    name_el = root.find("DOCUMENT-NAME")
    company_el = root.find("COMPANY-NAME")
    body = root.find("BODY")
    walker = _Walker()
    if body is not None:
        walker.walk(body)
    return ParsedFile(
        file_name=file_name,
        doc_kind=name_el.get("ACODE") if name_el is not None else None,
        doc_kind_name=clean_text(name_el) if name_el is not None else None,
        company_name=clean_text(company_el) if company_el is not None else None,
        sections=walker.sections,
        parser=method,
    )


def section_rows(rcept_no: str, parsed: ParsedFile) -> list[tuple]:
    """document_section 테이블 행. 컬럼 순서는 sql/schema.sql과 같다."""
    rows = []
    for s in parsed.sections:
        text = s.text
        rows.append((rcept_no, parsed.file_name, parsed.doc_kind, parsed.doc_kind_name, s.section_id, s.parent_section_id,
                     s.depth, s.atoc_id, s.aid, s.assoc_note, s.title, s.path, s.is_note, s.explicit, text,
                     json.dumps([t.to_dict() for t in s.tables], ensure_ascii=False), len(text), len(s.tables)))
    return rows
