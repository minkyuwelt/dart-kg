"""FastAPI: 기존 Python 함수를 HTTP로 감싼다 (Phase 3 PR 11, 결정 0013). 새 로직은 없다.

    uvicorn src.api.main:app --port 8000        # 노트북. 그다음 http://127.0.0.1:8000/docs
    API_RETRIEVER=dense:kure-v3:section_path uvicorn ...   # Neo4j 없이 DuckDB 벡터 검색으로

엔드포인트
    GET  /health                                  DuckDB·Neo4j 연결, 임베딩 모델, LLM 키 유무, 종합 판정(status)
    POST /ask                                     질문 → 답·인용·근거 링크 (src/rag/ask). use_llm=false면 검색만
                                                  그래프 질문이면 graph(관계표·파생 값·실행 기록)도 (0011)
    GET  /changes?since=&until=&corp=             변화 리포트 (src/reports/changes) JSON
    GET  /changes/text?since=&until=&corp=&section=  문장 변화 (src/reports/text_changes, 0012 결정 4) JSON
    GET  /corps                                   수집 대상 회사 목록
    GET  /corps/{corp_code}/executives?as_of=     그 날짜의 임원 (src/loaders/as_of)
    GET  /corps/{corp_code}/shareholders?as_of=   그 날짜의 최대주주
    GET  /corps/{corp_code}/financials            연도별 재무 숫자·비율, 연결/별도 (뷰 financial_ratio, 0015)

자원 관리
    - 임베딩 모델(kure-v3, 2GB)과 Neo4j 드라이버는 서버가 뜰 때 한 번 열어 state에 둔다 (lifespan)
    - DuckDB는 요청마다 읽기 전용으로 열고 바로 닫는다. 서버가 연결을 쥐고 있으면 Dagster의 쓰기가 막힌다 (CLAUDE.md 잠금 규칙)
    - LLM 클라이언트는 요청마다 만든다 (가볍고, 키가 없으면 503으로 알린다)
    - 테스트는 create_app(embedder=, driver=, llm_factory=, picker_factory=)에 가짜를 꽂는다
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Callable

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src.graph.query import REL_LABELS
from src.rag.retrievers import make_retriever, parse_retriever_name
from src.loaders.as_of import corp_page, executives_as_of, shareholders_as_of, target_corps
from src.loaders.concurrent_positions import PERSON_METHOD_LABELS
from src.loaders.financial_ratio import financial_table
from src.loaders.duckdb_store import connect, is_lock_error
from src.rag.ask import VIEWER_URL, ask
from src.reports.changes import CHANGE_KINDS, PCT_THRESHOLD, build_report, change_direction, summarize
from src.reports import text_changes as tc

DEFAULT_RETRIEVER = "graph:hybrid:kure-v3"   # 그래프 질문이 아니면 neo4j:hybrid:kure-v3와 같다 (0011)


DEFAULT_CORS_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]   # web/ 개발 서버 (vite.config.ts의 포트)
KEY_HEADER = "X-OpenAI-Key"   # 보는 사람이 자기 OpenAI 키를 실어 보내는 헤더 (0013). 서버는 그 요청에만 쓰고 저장·기록하지 않는다
NO_KEY_MESSAGE = "LLM 키가 없습니다. 화면의 'OpenAI 키' 칸에 자기 키를 넣거나(브라우저에만 저장), 서버 .env에 OPENAI_API_KEY를 두세요."


def cors_origins() -> list[str]:
    load_dotenv()
    raw = os.getenv("API_CORS_ORIGINS", "")
    return [o.strip().rstrip("/") for o in raw.split(",") if o.strip()] or DEFAULT_CORS_ORIGINS


def api_settings() -> dict:
    load_dotenv()
    return {
        "retriever": os.getenv("API_RETRIEVER") or DEFAULT_RETRIEVER,
        "embed_device": os.getenv("API_EMBED_DEVICE") or None,   # 'cpu'로 두면 GPU 없는 서버 상황을 노트북에서 재 볼 수 있다 (0013)
    }


# ----- 요청·응답 모델 -----

class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    k: int = Field(5, ge=1, le=20)
    use_llm: bool = True
    corp_filter: bool = True  # 질문에 회사명이 있으면 그 회사 보고서로 좁힌다 (0009 3단계)


class HitOut(BaseModel):
    n: int
    rcept_no: str
    corp_code: str | None = None   # 공시를 낸 회사. 화면이 회사 페이지로 이어 준다
    corp_name: str | None = None
    path: str
    label: str
    score: float
    snippet: str
    url: str
    cited: bool


class AnswerOut(BaseModel):
    text: str
    citations: list[int]
    model: str
    not_found: bool
    input_tokens: int
    output_tokens: int


class GraphRelationOut(BaseModel):
    src: str
    src_corp_code: str | None = None   # 수집 대상 회사일 때만(회사 페이지가 있는 회사). 사람·해외 법인·펀드는 None
    rel: str
    rel_label: str                    # 관계 종류의 화면 이름 (src/graph/query.REL_LABELS)
    dst: str
    dst_corp_code: str | None = None
    value: str                        # 화면용(금액은 조·억, query.won_label). LLM 맥락은 원 단위 그대로라 답의 숫자와 자릿수가 다를 수 있다
    valid_from: str | None
    valid_to: str | None
    source_rcept_no: str | None
    url: str | None


class GraphDerivedOut(BaseModel):
    rule: str
    subject: str | None
    value: str


class GraphOut(BaseModel):
    """그래프 템플릿을 썼을 때만. trace = 어떤 규칙·템플릿·빈칸으로 몇 개를 찾았나 (틀린 답을 따라가 보기 위해)."""
    n: int                      # LLM에 넘긴 번호 (조각 뒤 마지막). answer.citations에 있으면 인용된 것
    cited: bool
    trace: dict
    relations: list[GraphRelationOut]
    derived: list[GraphDerivedOut]


class AskResponse(BaseModel):
    question: str
    retriever: str
    answer: AnswerOut | None
    hits: list[HitOut]
    graph: GraphOut | None = None
    graph_error: str | None = None   # 그래프 질의가 실패해 공시 검색만 쓴 경우 그 이유


class ChangeOut(BaseModel):
    kind: str
    kind_label: str
    direction: str                    # new | gone | changed (src/reports/changes.change_direction)
    subject: str
    before: str
    after: str
    note: str


class ReportChangesOut(BaseModel):
    rcept_no: str
    corp_code: str
    corp_name: str
    report_nm: str
    rcept_dt: date
    stlm_dt: date | None
    prev_stlm_dt: date | None
    url: str
    changes: list[ChangeOut]


class ChangesResponse(BaseModel):
    since: date
    until: date
    pct_threshold: float
    summary: dict                     # summarize() + kind_labels(종류 코드 → 이름)
    reports: list[ReportChangesOut]


class SectionDiffOut(BaseModel):
    path: str
    status: str                       # changed | numbers_only | same | added | removed
    replaced: list[list[str]]         # [전년 문장, 이번 문장] 자리가 같은 짝
    removed: list[str]
    added: list[str]
    numbers_only: int
    sentences_before: int
    sentences_after: int
    parts_before: int                 # 묶음에 든 전년 절 수. 둘 중 하나라도 1보다 크면 상위 절로 묶어 견준 것
    parts_after: int
    text_changes: int


class TextChangesOut(BaseModel):
    rcept_no: str
    corp_code: str
    corp_name: str
    report_nm: str
    rcept_dt: date
    url: str
    prev_rcept_no: str | None         # 전년 같은 종류 보고서. None이면 비교 대상 없음
    prev_report_nm: str | None
    prev_url: str | None
    sections: list[SectionDiffOut]


class TextChangesResponse(BaseModel):
    since: date
    until: date
    section_words: list[str]
    summary: dict
    reports: list[TextChangesOut]


# ----- 앱 -----

def _open_duckdb():
    try:
        return connect(read_only=True)
    except Exception as e:  # 잠금이면 "잠시 뒤 다시"를 503으로
        if is_lock_error(e):
            raise HTTPException(503, "DuckDB가 다른 프로세스(백필·Dagster)에 열려 있습니다. 잠시 뒤 다시 시도하세요.") from e
        raise


def _with_url(row: dict) -> dict:
    row["url"] = VIEWER_URL.format(rcept_no=row["source_rcept_no"])
    return row


def create_app(embedder=None, driver=None, llm_factory: Callable | None = None, retriever_name: str | None = None,
               picker_factory: Callable | None = None) -> FastAPI:
    s = api_settings()
    retriever_name = retriever_name or s["retriever"]
    spec = parse_retriever_name(retriever_name)   # 이름 문법은 검색기 쪽이 해석한다 (코드 리뷰 A3)
    needs_neo4j, needs_embedder = spec.needs_neo4j, spec.needs_embedder

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 무거운 것은 여기서 한 번. 테스트가 가짜를 줬으면 그대로 쓴다
        if needs_embedder and app.state.embedder is None:
            from src.rag.embedding import LocalEmbedder
            app.state.embedder = LocalEmbedder(spec.model, device=s["embed_device"], fp16=s["embed_device"] != "cpu")
        if needs_neo4j and app.state.driver is None:
            from src.graph.client import connect as graph_connect
            app.state.driver = graph_connect()
        yield
        if needs_neo4j and app.state.driver is not None:
            app.state.driver.close()

    app = FastAPI(title="dart-kg API", version="0.1", lifespan=lifespan,
                  description="4대 금융지주·자회사 공시를 시간축 위에 꿰어 질문에 근거 공시와 함께 답하는 API. 답은 공시 원문 조각에서만 만들고, 수치는 공시 그대로이며 투자 판단용이 아니다.")
    app.state.embedder, app.state.driver = embedder, driver
    app.state.retriever_name = retriever_name
    # 화면(web/, 다른 출처)에서 부를 수 있게. 허용 출처는 .env의 API_CORS_ORIGINS (쉼표로 여러 개). 비우면 노트북의 Vite 개발 서버만 (0013)
    app.add_middleware(CORSMiddleware, allow_origins=cors_origins(), allow_methods=["GET", "POST"], allow_headers=["Content-Type", KEY_HEADER])

    # LLM 키는 둘 중 하나: 요청 헤더 X-OpenAI-Key(보는 사람의 키 — 브라우저에만 저장되고 서버는 이 요청에만 쓰고 버린다) 또는 서버 .env의 OPENAI_API_KEY.
    # 공개 서버에는 .env 키를 두지 않아 내 키가 쓰일 길을 없앤다 (0013 "키")
    def make_llm(api_key: str | None):
        if llm_factory is not None:
            return llm_factory(api_key=api_key)
        from src.rag.llm import OpenAILLM
        try:
            return OpenAILLM(api_key=api_key)
        except SystemExit as e:  # 키 없음
            raise HTTPException(503, NO_KEY_MESSAGE) from e

    def make_picker(api_key: str | None):
        """규칙이 못 고른 질문에서 템플릿 번호만 고르는 LLM (0011). 답변 LLM을 쓸 때만 함께 쓴다."""
        if picker_factory is not None:
            return picker_factory(api_key=api_key)
        from src.graph.picker import LLMPicker
        try:
            return LLMPicker(api_key=api_key)
        except SystemExit as e:
            raise HTTPException(503, NO_KEY_MESSAGE) from e

    @app.get("/health")
    def health() -> dict:
        out = {"status": "ok", "retriever": retriever_name, "embedder": getattr(app.state.embedder, "name", None), "duckdb": "ok", "neo4j": "not used",
               "llm_key": bool(os.getenv("OPENAI_API_KEY"))}
        try:
            with _open_duckdb() as con:
                out["documents_with_chunks"] = con.execute("SELECT count(DISTINCT rcept_no) FROM chunk").fetchone()[0]
        except HTTPException as e:
            out["duckdb"] = e.detail
        if needs_neo4j:
            try:
                app.state.driver.verify_connectivity()
                out["neo4j"] = "ok"
            except Exception as e:
                out["neo4j"] = f"연결 실패: {type(e).__name__}"
        # 종합 판정과 문제 문구는 서버가 만든다. 화면은 status와 problems만 보여 준다 (코드 리뷰 A3)
        out["problems"] = ([f"DuckDB {out['duckdb']}"] if out["duckdb"] != "ok" else []) + \
                          ([f"Neo4j {out['neo4j']}"] if out["neo4j"] not in ("ok", "not used") else [])
        if out["problems"]:
            out["status"] = "degraded"
        return out

    @app.post("/ask", response_model=AskResponse)
    def post_ask(req: AskRequest, x_openai_key: str | None = Header(default=None, alias=KEY_HEADER)) -> AskResponse:
        api_key = (x_openai_key or "").strip() or None
        llm = make_llm(api_key) if req.use_llm else None
        with _open_duckdb() as con:
            try:
                retriever = make_retriever(retriever_name, con, corp_filter=req.corp_filter, embedder=app.state.embedder, driver=app.state.driver,
                                           picker=make_picker(api_key) if (llm is not None and spec.kind == "graph") else None)
                result = ask(req.question, retriever, llm, req.k, con)
            except SystemExit as e:
                raise HTTPException(500, str(e)) from e
            except Exception as e:
                if type(e).__name__ == "AuthenticationError":   # openai.AuthenticationError — 헤더로 온 키가 틀림. openai를 여기서 import하지 않으려고 이름으로 본다
                    raise HTTPException(401, "OpenAI 키가 맞지 않습니다. 키를 확인해 다시 넣어 주세요.") from e
                raise
            # 회사 페이지로 잇는 데 필요한 것: 조각의 공시를 낸 회사, 관계표의 회사가 수집 대상인지
            corp_of = dict(con.execute("SELECT rcept_no, corp_code FROM disclosure WHERE rcept_no IN (SELECT UNNEST(?))",
                                       [[h.rcept_no for h in result.hits]]).fetchall()) if result.hits else {}
            targets = dict(con.execute("SELECT corp_code, corp_name FROM target_corp").fetchall())
        cited = {n for n, _ in result.cited_hits}
        hits = [HitOut(n=i + 1, rcept_no=h.rcept_no, corp_code=corp_of.get(h.rcept_no), corp_name=targets.get(corp_of.get(h.rcept_no)),
                       path=h.path, label=result.labels[i], score=round(h.score, 4), snippet=h.snippet,
                       url=VIEWER_URL.format(rcept_no=h.rcept_no), cited=(i + 1) in cited) for i, h in enumerate(result.hits)]
        page_of = lambda code: code if code in targets else None   # noqa: E731 — 회사 페이지가 있는 회사만
        a = result.answer
        answer = AnswerOut(text=a.text, citations=a.citations, model=a.model, not_found=a.not_found,
                           input_tokens=a.input_tokens, output_tokens=a.output_tokens) if a else None
        graph = None
        if result.graph is not None:
            g = result.graph
            graph = GraphOut(
                n=result.graph_number, cited=result.graph_cited, trace=g.trace(),
                relations=[GraphRelationOut(src=r["src"], src_corp_code=page_of(r.get("src_corp_code")), rel=r["rel"], rel_label=REL_LABELS.get(r["rel"], r["rel"]),
                                            dst=r["dst"], dst_corp_code=page_of(r.get("dst_corp_code")), value=r.get("value_label") or r["value"], valid_from=r["valid_from"],
                                            valid_to=r["valid_to"], source_rcept_no=r["source_rcept_no"],
                                            url=VIEWER_URL.format(rcept_no=r["source_rcept_no"]) if r["source_rcept_no"] else None)
                           for r in g.relations],
                derived=[GraphDerivedOut(rule=d["rule"], subject=d["subject"], value=d.get("value_label") or d["value"]) for d in g.derived])
        return AskResponse(question=req.question, retriever=retriever.name, answer=answer, hits=hits,
                           graph=graph, graph_error=result.graph_error)

    @app.get("/changes", response_model=ChangesResponse)
    def get_changes(since: date | None = None, until: date | None = None, days: int = Query(7, ge=1, le=366),
                    corp: list[str] | None = Query(None)) -> ChangesResponse:
        until = until or date.today()
        since = since or until - timedelta(days=days)
        if since > until:
            raise HTTPException(422, "since가 until보다 늦습니다")
        with _open_duckdb() as con:
            results = build_report(con, since, until, corp)
        reports = [ReportChangesOut(rcept_no=r.rcept_no, corp_code=r.corp_code, corp_name=r.corp_name, report_nm=r.report_nm, rcept_dt=r.rcept_dt,
                                    stlm_dt=r.stlm_dt, prev_stlm_dt=r.prev_stlm_dt, url=r.url,
                                    changes=[ChangeOut(kind=c.kind, kind_label=CHANGE_KINDS[c.kind], direction=change_direction(c.kind),
                                                               subject=c.subject, before=c.before, after=c.after, note=c.note)
                                             for c in r.changes]) for r in results]
        summary = summarize(results)
        summary["kind_labels"] = {k: CHANGE_KINDS[k] for k in summary["by_kind"]}
        return ChangesResponse(since=since, until=until, pct_threshold=PCT_THRESHOLD, summary=summary, reports=reports)

    @app.get("/changes/text", response_model=TextChangesResponse)
    def get_text_changes(since: date | None = None, until: date | None = None, days: int = Query(7, ge=1, le=366),
                         corp: list[str] | None = Query(None), section: list[str] | None = Query(None)) -> TextChangesResponse:
        """문장 변화(0012 결정 4): 기간 안에 접수된 정기보고서를 전년 같은 종류 보고서와 절 단위로 비교. section은 비교할 절 경로의 낱말(여러 개)."""
        until = until or date.today()
        since = since or until - timedelta(days=days)
        if since > until:
            raise HTTPException(422, "since가 until보다 늦습니다")
        words = tuple(w.strip() for w in section if w.strip()) if section else tc.SECTION_WORDS_DEFAULT
        with _open_duckdb() as con:
            results = tc.build_text_report(con, since, until, corp, words)
        reports = [TextChangesOut(rcept_no=r.rcept_no, corp_code=r.corp_code, corp_name=r.corp_name, report_nm=r.report_nm, rcept_dt=r.rcept_dt,
                                  url=r.url, prev_rcept_no=r.prev_rcept_no, prev_report_nm=r.prev_report_nm, prev_url=r.prev_url,
                                  sections=[SectionDiffOut(path=d.path, status=d.status, replaced=[list(x) for x in d.replaced], removed=d.removed,
                                                           added=d.added, numbers_only=d.numbers_only, sentences_before=d.sentences_before,
                                                           sentences_after=d.sentences_after, parts_before=d.parts_before, parts_after=d.parts_after,
                                                           text_changes=d.text_changes) for d in r.sections])
                   for r in results]
        return TextChangesResponse(since=since, until=until, section_words=list(words), summary=tc.summarize(results), reports=reports)

    @app.get("/corps")
    def get_corps() -> list[dict]:
        with _open_duckdb() as con:
            return target_corps(con)

    def _check_corp(con, corp_code: str) -> None:
        if con.execute("SELECT 1 FROM target_corp WHERE corp_code = ?", [corp_code]).fetchone() is None:
            raise HTTPException(404, f"수집 대상에 없는 corp_code: {corp_code}")

    @app.get("/corps/{corp_code}")
    def get_corp(corp_code: str, as_of: date | None = None) -> dict:
        """회사 페이지 한 번에 (0013): 개요·최신 정기보고서, as_of 날짜의 임원·최대주주·출자, 지주 겸직 표의 자리(0014), 지분 추이.
        화면이 한 요청으로 받고 DuckDB도 한 번만 연다. 모든 표 행에 근거 공시 링크(url)를 붙이고, 생년월은 어디에도 없다."""
        as_of = as_of or date.today()
        with _open_duckdb() as con:
            page = corp_page(con, corp_code, as_of)
        if page is None:
            raise HTTPException(404, f"수집 대상에 없는 corp_code: {corp_code}")
        if page["corp"]["latest_report"]:
            _with_url(page["corp"]["latest_report"])
        for g in page["corp"]["filing_gaps"]:   # in_filing_gap은 이 목록의 한 원소라 같이 url이 붙는다
            _with_url(g)
        for key in ("executives", "shareholders", "investments", "concurrent_positions", "stake_history"):
            page[key] = [_with_url(r) for r in page[key]]
        for c in page["concurrent_positions"]:
            c["person_method_label"] = PERSON_METHOD_LABELS.get(c["person_method"], c["person_method"])
        return page

    @app.get("/corps/{corp_code}/executives")
    def get_executives(corp_code: str, as_of: date | None = None, outside_only: bool = False) -> dict:
        as_of = as_of or date.today()
        with _open_duckdb() as con:
            _check_corp(con, corp_code)
            rows = [_with_url(r) for r in executives_as_of(con, corp_code, as_of, outside_only)]
        return {"corp_code": corp_code, "as_of": as_of, "outside_only": outside_only, "count": len(rows), "executives": rows}

    @app.get("/corps/{corp_code}/shareholders")
    def get_shareholders(corp_code: str, as_of: date | None = None) -> dict:
        as_of = as_of or date.today()
        with _open_duckdb() as con:
            _check_corp(con, corp_code)
            rows = [_with_url(r) for r in shareholders_as_of(con, corp_code, as_of)]
        return {"corp_code": corp_code, "as_of": as_of, "count": len(rows), "shareholders": rows}

    @app.get("/corps/{corp_code}/financials")
    def get_financials(corp_code: str) -> dict:
        """연도별 자산총계·자본총계·당기순이익과 비율 5개 (0015 결정 3·4). 연결(CFS)·별도(OFS)를 한 번에 주고 화면이 고른다.
        비율은 소수(0.0897 = 8.97%), 금액은 원. 행마다 근거 보고서 url, 전년 값을 다른 보고서에서 가져왔으면 prev_url도.
        숫자가 없는 회사(사업보고서를 내지 않는 곳)는 빈 목록과 note."""
        with _open_duckdb() as con:
            _check_corp(con, corp_code)
            table = financial_table(con, corp_code)
        for rows in table["fs_divs"].values():
            for r in rows:
                r["url"] = VIEWER_URL.format(rcept_no=r["rcept_no"])
                r["prev_url"] = VIEWER_URL.format(rcept_no=r["prev_rcept_no"]) if r["prev_rcept_no"] else None
        return table

    return app


app = create_app()
