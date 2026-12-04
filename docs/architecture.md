# dart-kg 시스템 아키텍처

처음 보는 사람을 위한 한 장짜리 설명입니다. 그림은 `docs/images/architecture/src/`의 HTML을 Playwright로 찍은 것이라, 내용이 바뀌면 HTML을 고치고 `node render.js`로 다시 만듭니다. 왜 이렇게 골랐는지의 근거는 `docs/decisions/`에 번호별로 있고, 이 문서는 "무엇이 어디에 있고 어떻게 흐르는가"만 다룹니다.

## 한 줄 요약

금융지주 4곳과 자회사 59곳의 DART 공시를 매일 받아 **DuckDB 파일 하나**에 원본부터 쌓고, 거기서 **Neo4j**에 관계 그래프·조각 벡터·전문검색 색인을 다시 만들어, 자연어 질문에 **근거 공시 번호가 붙은 답**을 돌려주는 시스템입니다.

![전체 구성](images/architecture/overview.png)

쓰는 기술을 한 줄로 줄이면: 수집·정리는 **Python**(DART 호출은 `requests`, 원문 XML은 `lxml`), 매일 돌리는 건 **Dagster**, 원본 저장은 **DuckDB**, 임베딩은 **KURE-v3**(한국어, GPU), 그래프·벡터·전문검색은 **Neo4j**(Docker, 전문검색은 Lucene `cjk`), 답 생성은 **OpenAI API**, 화면은 **FastAPI** + **React/Vite**(Vercel), 노트북 공개는 **Cloudflare Tunnel**. 각 기술을 고른 이유는 아래 구성 요소 표의 결정 문서 링크에 있습니다.

## 누가, 무엇을 묻나

은행·금융 쪽에서 일하는 사람이 "2023년 3월 31일 기준 신한은행의 최대주주는 누구였고 근거 공시는 무엇인가", "KB금융 임원 중 자회사에 겸직하는 사람은", "동양생명은 신용위험을 어떻게 관리하는가"처럼 **여러 회사·여러 보고서·특정 시점**을 한 번에 묻습니다. 공시 한 건을 읽어서는 답이 안 나오는 질문들입니다(업무 질문 11개: `docs/plans/usecases.md`). 답에는 반드시 어느 공시에서 나온 값인지 접수번호(`rcept_no`)와 DART 뷰어 링크가 붙습니다.

## 구성 요소

| 구성 요소 | 기술 | 코드 | 하는 일 | 왜 이것인가 |
|---|---|---|---|---|
| 수집 | Python + `requests` (단일 창구 `dart_client.py`) | `src/collectors/` | 공시 목록·기업개황·정기보고서 주요정보·재무제표·원문 ZIP을 받아 **원본 그대로** 저장 | 하루 호출 한도(약 2만 건)가 있어 한 번 받은 것은 다시 부르지 않게 |
| 원본 저장소 | **DuckDB** 파일 하나 | `sql/schema.sql`, `src/loaders/duckdb_store.py` | 원본 JSON, 정규화 표, 관계 표, 절·조각·벡터까지 전부 | 쓰는 프로세스가 하나뿐이라 서버 DB가 필요 없고, 집계 질의가 빠르다 ([0001](decisions/0001-tech-stack.md)) |
| 정규화 | Python | `src/loaders/` | 이름 → corp_code 연결, 사람 식별(이름·생년월·성별), 관계 행에 사실 시간·기록 시간 부여 | 시점 질문에 답하려면 모든 관계가 "언제부터 언제까지, 어느 공시가 말했나"를 들고 있어야 한다 ([0005](decisions/0005-temporal-model.md), [0006](decisions/0006-person-identity.md)) |
| 파싱·청킹 | Python (XML 파서) | `src/loaders/document_parser.py`, `chunking.py` | 사업보고서 XML → 절(section) 트리 → 1,000자 조각 + "회사 \| 보고서 \| 절 경로" 꼬리표 | 조각이 어느 절에서 왔는지 알아야 "주석 42번" 같은 질문을 맞힌다 ([0007](decisions/0007-xml-parser.md), [0008](decisions/0008-chunking.md)) |
| 임베딩 | KURE-v3 (한국어 임베딩, 1,024차원), GPU | `src/rag/embedding.py` | 조각 → 벡터. 글이 바뀐 조각만 다시 계산(해시 비교) | 한국어 평가에서 bge-m3·KURE-v1보다 높았다 ([0009](decisions/0009-embedding.md)) |
| 오케스트레이션 | **Dagster** | `src/pipeline/definitions.py` | 자산 의존 그래프 + 스케줄 8개 + 품질 검사 | "규칙을 고쳤으니 영향받는 파생물만 다시 만든다"를 자산 의존으로 표현 ([0001](decisions/0001-tech-stack.md)) |
| 그래프·검색 저장소 | **Neo4j** (Docker) | `src/graph/load_chunks.py`, `load_relations.py` | DuckDB에서 노드·관계·벡터·전문검색 색인을 재생성 | 벡터로 찾은 조각에서 회사·임원·지분 경로로 이어 가는 질의를 한 저장소에서 한 번에 ([0011](decisions/0011-graph-schema-and-graphrag.md), 한국어 전문검색은 [0004](decisions/0004-korean-fulltext.md)) |
| 질의 | 라우터 + 고정 Cypher 템플릿 9개 + 하이브리드 검색(RRF) | `src/graph/router.py`, `templates.py`, `src/rag/retrievers/` | 질문 종류를 가려 그래프 템플릿 또는 조각 검색으로 보내고, 결과를 LLM에 넘김 | LLM이 Cypher를 직접 쓰게 하지 않는다(정확도 60~77%). 템플릿 밖 질문은 "답할 수 없다"고 말한다 ([0011](decisions/0011-graph-schema-and-graphrag.md)) |
| 답 생성 | OpenAI Responses API, JSON 스키마 출력 | `src/rag/llm.py`, `ask.py` | 관계표 + 조각 5개(+이웃 조각)를 주고 인용 번호가 붙은 답을 받아 접수번호·뷰어 링크로 바꿈 | 근거 없는 문장을 못 쓰게 구조화 출력 ([0010](decisions/0010-retrieval-and-llm.md)) |
| API | FastAPI | `src/api/main.py` | `/ask`, `/changes`, `/corps/{corp_code}/…` — 기존 함수를 HTTP로 감싸기만 | 화면과 로직을 분리 ([0013](decisions/0013-ui-and-deploy.md)) |
| 화면 | Vite + React | `web/` | 질문, 변화 리포트, 회사 페이지, 질문 이력 네 페이지. API 응답을 그대로 보여 주고 새 로직은 두지 않음 | 같은 문서 |
| 평가 | 질문 58개 + 채점 스크립트 | `eval/` | 검색 hit@5·MRR, LLM 답 채점, 라우팅 정확도. 결과 파일 두 개를 질문별로 비교 | 정답은 사람이 DART 뷰어에서 확인한 것만 ([0010](decisions/0010-retrieval-and-llm.md)) |

## 데이터 흐름 ① 매일 적재

노트북에서 `dagster dev`가 떠 있는 시각에 스케줄 8개가 차례로 돕니다. 각 단계는 **앞 단계가 새로 만든 것만** 처리합니다(이미 처리한 접수번호는 건너뛰고, 정정본은 다시).

![매일 적재](images/architecture/daily-pipeline.png)

- 한 번 받은 원본은 `raw_api_response`에 그대로 남습니다. 정규화 규칙을 고치면 API를 다시 부르지 않고 이 표에서 다시 만듭니다.
- 품질 검사(Dagster asset check)가 자산마다 붙어 있습니다. 대상 목록 완전성, corp_code 무결성, 접수번호 형식, `valid_from` 범위, 구간 방향, "현재 상태는 하나" 등.
- 아침에는 `python -m src.pipeline.status`로 스케줄 마지막 실행과 DuckDB ↔ Neo4j 수를 한 장으로 봅니다.

## 데이터 흐름 ② 질문 하나가 처리되는 길

![질문 하나가 처리되는 길](images/architecture/ask-flow.png)

- 그래프는 **닫힌 세계**로 봅니다. 기준일의 대상 회사 임원이 전부 들어 있으니 겸직 질의가 0행이면 "없음"이라고 답하고, 임원 표가 없는 회사가 있으면 그 범위를 함께 말합니다.
- 시점은 모든 관계에 같은 Cypher 조각 하나로 거릅니다. 끝난 관계·정정된 공시는 지우지 않고 닫아 두었기 때문에 "그때"를 물을 수 있습니다.
- 시간 값·지분율 곱 같은 **파생 값**은 코드가 계산하고, LLM은 그 값을 옮기기만 합니다. LLM이 추측해 만든 숫자는 답에 들어가지 않습니다.

## 두 저장소: 어디에 무엇이 있나

| | DuckDB `data/dartkg.duckdb` | Neo4j (Docker) |
|---|---|---|
| 역할 | 원본 창고. 수집·파싱·임베딩 결과를 전부 쌓음 | 찾기용 사본. DuckDB 일부를 그래프 모양으로 복사 |
| 공시 목록·기업 개황 | `disclosure`, `corp`, DART 원본 응답 | `Corp`, `Document` 노드(일부 속성) |
| 원문 ZIP | 파일 `data/documents/`, 메타만 표 | 없음 |
| 파싱한 절 | `document_section` | 없음 |
| 조각 | `chunk` (모든 전략) | `Chunk` 노드 (`section_path` 전략만) |
| 임베딩 벡터 | `chunk_embedding` (모델별 전부) | `Chunk.embedding` (KURE-v3 하나) + 벡터 인덱스 |
| 전문검색 색인 | 없음 | Lucene 인덱스 (`text_ft`, 한국어 정규화 [0004](decisions/0004-korean-fulltext.md)) |
| 관계표 | `investment`, `major_shareholder`, `executive`, `concurrent_position`, `person` — 이중 시간축 그대로 | `OWNS`, `HOLDS_POSITION`, `FORMERLY`, `FILED`, `HAS_CHUNK` — 탐색용으로 펼침 |
| 재무 | `financial_account` + 뷰 `financial_ratio` | 없음 (T9는 DuckDB를 읽음) |
| 쓰는 쪽 | Dagster 또는 CLI 한 프로세스 | `load_chunks`, `load_relations` |
| 읽는 쪽 | 변화 리포트, 회사 페이지, 이름 사전, 재무 | 조각 검색, 그래프 템플릿 |

**다시 만드는 비용** — 단계를 자르는 기준이 이것입니다.

| 잃은 것 | 복구 | 비용 |
|---|---|---|
| Neo4j 전체 | `load_chunks reset` → `build` → `load_relations build` | 10~20분, API 호출 없음 |
| 조각·절 (`chunk`, `document_section`) | `documents parse` → 조각 재생성 → 임베딩(바뀐 것만) | 임베딩 GPU 약 3시간(전체) |
| 정규화 표 | 원본 JSON에서 재생성 (Dagster 자산) | 몇 분, API 호출 없음 |
| 원본 JSON·ZIP | DART API 재수집 | 약 5,000~6,600건, 하루 한도 안 |

## 운영 환경과 배포

![운영 환경과 배포](images/architecture/ops-and-dev.png)

- Docker는 Neo4j에만 씁니다. 노트북에서 다른 수업 컨테이너가 7474·7687·5432 포트를 쓰고 있어 포트는 `.env`로 바꿉니다.
- 운영자 키(OpenAI·DART)는 `.env`에만 있고 노트북에서만 호출합니다. 공개 API 서버에는 운영자 키를 두지 않습니다([0013](decisions/0013-ui-and-deploy.md)).
- 서버가 노트북 한 대이므로 노트북이 꺼지면 서비스도 꺼집니다. 1인 포트폴리오 프로젝트라 받아들인 제약이고, 여러 대로 늘리려면 DuckDB 읽기용 사본을 떼어 배포하고 사용자 쓰기(질문 이력)만 서버 DB로 빼면 됩니다.

## 개발 흐름

운영 환경 그림의 오른쪽 절반이 개발 흐름입니다.


- 웹 환경에는 `.env`가 없어 DART·OpenAI를 부르지 못합니다. 웹에서 만든 코드는 노트북에서 돌려 보기 전까지 "미검증"이고 PR 설명에 그렇게 적습니다.
- 한 브랜치는 한 번에 한쪽만 만집니다. PR은 한 번에 하나, 그날 devlog는 마지막 PR에만.
- 테스트(`tests/`)는 DART API를 부르지 않습니다. 실제 API 검증은 노트북에서만.

## 평가

`eval/questions.jsonl`에 질문 58개(서술·정형표·시점·그래프·재무). 정답은 사람이 DART 뷰어에서 확인한 것만 넣습니다.

| 재는 것 | 명령 | 최근 결과 |
|---|---|---|
| 검색 hit@5 (공시 / 절) | `python -m eval.run --retrieval-only --retriever graph:hybrid:kure-v3 --filter corp --picker on` | 공시 1.000 · 절 0.792 (53개, 2026-12-04) |
| LLM 답 | `python -m eval.run --retriever … --id …` 뒤 채점표 | 맞음 54 / 부분 2 / 틀림 0 (58개, 2026-12-03) |
| 라우팅 | `python -m eval.routing` | 틀림 0 |
| 결과 둘 비교 | `python -m eval.compare` | 질문별 순위 변화 |

검색이 놓친 질문은 `PYTHONPATH=. python notebooks/rank_diag.py <id>`로 정답 조각이 벡터·전문검색·하이브리드에서 몇 등인지부터 봅니다.

## 더 읽을 것

| 궁금한 것 | 문서 |
|---|---|
| 왜 DuckDB + Dagster + Neo4j인가 | [0001](decisions/0001-tech-stack.md) |
| 대상 회사는 어떻게 정하나 | [0002](decisions/0002-target-scope.md) |
| 한국어 전문검색을 어떻게 했나 | [0004](decisions/0004-korean-fulltext.md) |
| 시점(이중 시간축) 모델 | [0005](decisions/0005-temporal-model.md) |
| 사람(임원) 식별 | [0006](decisions/0006-person-identity.md) |
| XML 파서, 청킹·임베딩 모델 선택 | [0007](decisions/0007-xml-parser.md), [0008](decisions/0008-chunking.md), [0009](decisions/0009-embedding.md) |
| 검색·답 생성 평가 기록 | [0010](decisions/0010-retrieval-and-llm.md) |
| 그래프 스키마·템플릿·GraphRAG | [0011](decisions/0011-graph-schema-and-graphrag.md), 조사 [phase4-research](plans/phase4-research.md) |
| 변화 리포트, 화면, 겸직, 재무제표 | [0012](decisions/0012-change-report.md), [0013](decisions/0013-ui-and-deploy.md), [0014](decisions/0014-concurrent-positions.md), [0015](decisions/0015-financial-statements.md) |
| 누가 쓰고 무엇을 묻나 | [usecases](plans/usecases.md) |
| 날짜별로 무슨 일이 있었나 | [devlog](devlog/) |
| 겪은 문제와 배운 것 | [README "겪은 문제와 배운 것"](../README.md#겪은-문제와-배운-것) |
