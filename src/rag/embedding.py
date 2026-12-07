"""조각 임베딩 (0009 실험). chunk.embed_text → 벡터 → chunk_embedding.

모델은 설정 이름(kure-v3 / kure-v1 / bge-m3)으로 고르고, 실제 HF 모델 id와 차원은 MODELS에 있다. 세 후보는 모두 로컬 모델이다
(사용자 결정 2026-11-24: 1차 비교에서 OpenAI 임베딩 API는 제외 — 유료, 공시 본문을 외부로 보냄, GPU가 있어 필요 없음).

sentence-transformers·torch는 노트북에만 설치한다(requirements-ml.txt). 이 모듈은 그 패키지를 **함수 안에서** import하므로
CI와 웹 환경에서도 import할 수 있고, 테스트는 FakeEmbedder 같은 가짜 임베더를 넣어 돈다.

멱등성: embed_chunks는 (chunk_id, model_name)이 없거나 text_hash가 바뀐 조각만 계산한다. 다시 돌려도 이미 있는 것은 건너뛴다.

CLI (노트북, API 호출 없음, GPU 사용):
    python -m src.rag.embedding build --model kure-v3 --strategy section_path          # 그 전략의 조각 전부 임베딩
    python -m src.rag.embedding build --model kure-v1 --strategy section_path --limit 2000   # 시간 재기용
    python -m src.rag.embedding build --model kure-v3 --strategy section_path --fp16         # 16비트로 (약 2배 빠름)
    python -m src.rag.embedding build --model bge-m3 --strategy section_path --batch 16       # 배치 크기 (기본 8)
    python -m src.rag.embedding build --model kure-v3 --strategy section_path --fp16 --rebuild # 지우고 전부 다시 (프롬프트 등 코드가 바뀐 뒤)
    python -m src.rag.embedding stats                                                # 모델·전략별 임베딩 수
    python -m src.rag.embedding prune                                                # chunk에 더는 없는 chunk_id의 벡터 삭제 (조각을 다시 자른 뒤)

build는 모델에 넣기 전에 "글이 같은 벡터"를 먼저 복사한다 (2026-12-07): chunk_id는 파일 안 순번(seq)을 품고 있어 파서·청커가
조각 하나를 더 만들면 그 뒤 조각의 chunk_id가 전부 바뀌는데, 글(embed_text 해시)이 같으면 벡터도 같다. 같은 모델·같은 해시의 벡터가
어느 chunk_id에든 있으면 복사하고, 정말 글이 바뀐 조각만 계산한다. 12-04에 주석 파서를 고치고 23만 개를 3시간 다시 임베딩한 뒤 넣은 규칙.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from typing import Protocol

import duckdb

from src.loaders.duckdb_store import connect


@dataclass(frozen=True)
class ModelSpec:
    hf_id: str
    dim: int                     # 저장하는 차원 (truncate_dim). 모델 원래 차원이 더 크면 앞에서 자른다 (Matryoshka)
    max_seq_length: int          # 조각은 1,000자(≈600토큰)라 이보다 길게 둘 이유가 없다. 길이를 줄이면 속도가 빨라진다
    note: str


MODELS: dict[str, ModelSpec] = {
    "kure-v3": ModelSpec("nlpai-lab/KURE-v3", 1024, 1024, "단일 벡터 1.1B, 원래 2048차원을 1024로 잘라 씀 (계획: 성능 99% 유지). 모델 카드의 query prompt 확인 필요"),
    "kure-v1": ModelSpec("nlpai-lab/KURE-v1", 1024, 1024, "bge-m3를 한국어로 미세조정, 568M"),
    "bge-m3": ModelSpec("BAAI/bge-m3", 1024, 1024, "다국어 기준선, 568M"),
}


class Embedder(Protocol):
    name: str
    dim: int

    def encode(self, texts: list[str], batch_size: int = 32, is_query: bool = False) -> list[list[float]]: ...


class LocalEmbedder:
    """sentence-transformers 로컬 모델. GPU가 있으면 자동으로 쓴다. 정규화된 벡터를 돌려주므로 코사인 = 내적."""

    def __init__(self, name: str, device: str | None = None, fp16: bool = False):
        if name not in MODELS:
            raise ValueError(f"모르는 임베딩 모델: {name} (가능: {', '.join(MODELS)})")
        self.name = name
        self.spec = MODELS[name]
        self.dim = self.spec.dim
        self.fp16 = fp16
        from sentence_transformers import SentenceTransformer  # 노트북 전용 패키지 — 함수 안 import

        model_kwargs = {}
        if fp16:
            # 16비트 실수로 계산. GPU에서 보통 2배 가까이 빨라지고 검색 품질은 거의 그대로 (0009에서 fp32와 비교해 기록).
            # 2026-11-24 kure-v1 fp32: RTX 4070 노트북에서 1,000개당 50초 → 30만 조각이면 4시간, kure-v3는 8시간 → 하루 밤 경계
            import torch
            model_kwargs["torch_dtype"] = torch.float16
        self.model = SentenceTransformer(self.spec.hf_id, device=device, truncate_dim=self.spec.dim, model_kwargs=model_kwargs)
        self.model.max_seq_length = min(self.model.max_seq_length or self.spec.max_seq_length, self.spec.max_seq_length)
        # 모델이 접두어(prompt)를 정해 두었으면 그대로 따른다: 질문에는 prompts.query, 조각(문서)에는 prompts.document 또는 passage.
        # 둘 중 하나만 붙이면 질문과 조각이 다른 조건으로 변환되어 서로 안 맞는다 — 2026-11-25 kure-v3(query: / passage: 접두어,
        # Mistral 계열 디코더)에서 조각에 접두어를 빠뜨려 hit@5 섹션 0.556 → 0.222로 무너졌던 원인. bge-m3·kure-v1은 접두어가 없다
        prompts = getattr(self.model, "prompts", None) or {}
        self.query_prompt_name = "query" if "query" in prompts else None
        self.doc_prompt_name = next((k for k in ("document", "passage") if k in prompts), None)

    def encode(self, texts: list[str], batch_size: int = 32, is_query: bool = False) -> list[list[float]]:
        kwargs = {"batch_size": batch_size, "normalize_embeddings": True, "convert_to_numpy": True, "show_progress_bar": False}
        prompt_name = self.query_prompt_name if is_query else self.doc_prompt_name
        if prompt_name:
            kwargs["prompt_name"] = prompt_name
        vectors = self.model.encode(texts, **kwargs)
        return [[float(x) for x in v] for v in vectors]


def pending_chunks(con: duckdb.DuckDBPyConnection, model_name: str, strategy: str, limit: int | None = None) -> list[tuple[str, str, str]]:
    """아직 임베딩이 없거나 해시가 바뀐 조각: [(chunk_id, text_hash, embed_text)]."""
    sql = """
        SELECT c.chunk_id, c.text_hash, c.embed_text
        FROM chunk c LEFT JOIN chunk_embedding e ON e.chunk_id = c.chunk_id AND e.model_name = ?
        WHERE c.strategy = ? AND (e.chunk_id IS NULL OR e.text_hash <> c.text_hash)
        ORDER BY c.rcept_no, c.file_name, c.seq
    """
    params: list = [model_name, strategy]
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return con.execute(sql, params).fetchall()


def reuse_embeddings(con: duckdb.DuckDBPyConnection, model_name: str, strategy: str) -> int:
    """벡터가 없거나 해시가 바뀐 조각 중, 같은 모델·같은 해시의 벡터가 (다른 chunk_id로라도) 이미 있으면 복사해 넣는다. 넣은 수를 돌려준다.

    조각 순번이 밀려 chunk_id만 바뀐 경우(파서·청커 수정 뒤 전체 재청킹)에 글이 같은 조각을 다시 계산하지 않기 위한 것.
    옛 chunk_id의 행은 여기서 지우지 않는다(복사 원본이므로) → 끝난 뒤 prune_embeddings.

    보고서 하나씩 처리한다 (2026-12-07). 처음에는 모델의 모든 벡터(31만 개 × 1,024 float ≈ 수 GB)를 임시 표로 한 번에 떠서
    WSL 메모리가 바닥나 연결이 끊겼다. 조각 글 끝에 회사명·보고서·경로 꼬리표가 붙으므로 같은 해시는 같은 보고서 안에만 있고,
    보고서 하나의 벡터는 수천 개라 임시 표가 작다.
    """
    need_sql = """
        SELECT c.chunk_id, c.text_hash FROM chunk c
        LEFT JOIN chunk_embedding e ON e.chunk_id = c.chunk_id AND e.model_name = ?
        WHERE c.strategy = ? AND c.rcept_no = ? AND (e.chunk_id IS NULL OR e.text_hash <> c.text_hash)"""
    rcept_nos = [r[0] for r in con.execute(
        """SELECT DISTINCT c.rcept_no FROM chunk c
           LEFT JOIN chunk_embedding e ON e.chunk_id = c.chunk_id AND e.model_name = ?
           WHERE c.strategy = ? AND (e.chunk_id IS NULL OR e.text_hash <> c.text_hash) ORDER BY 1""",
        [model_name, strategy]).fetchall()]
    total = 0
    for rcept_no in rcept_nos:
        prefix = f"{strategy}:{rcept_no}:%"
        con.begin()
        try:
            # 0) 이 보고서의 복사 원본을 먼저 떠 둔다 (해시 → 벡터, 필요한 해시만). 1)에서 지우는 행이 다른 조각의 원본일 수 있다
            #    (순번이 한 칸씩 밀리면 늘 그렇다). 옛 순번의 행(chunk 표에는 없음)도 원본이 되므로 chunk_id 접두어로 고른다
            con.execute(f"""CREATE OR REPLACE TEMP TABLE _reuse_src AS
                            SELECT e.text_hash, first(e.dim) AS dim, first(e.vector) AS vector FROM chunk_embedding e
                            WHERE e.model_name = ? AND e.chunk_id LIKE ? AND e.text_hash IN (SELECT text_hash FROM ({need_sql}))
                            GROUP BY e.text_hash""",
                        [model_name, prefix, model_name, strategy, rcept_no])
            # 1) 해시가 바뀐 내 행은 지운다 (복사 원본이 있는 것만 — 없는 것은 embed_chunks가 다시 계산하며 지운다)
            con.execute(
                """DELETE FROM chunk_embedding mine WHERE mine.model_name = ? AND mine.chunk_id LIKE ? AND EXISTS (
                       SELECT 1 FROM chunk c JOIN _reuse_src s USING (text_hash)
                       WHERE c.chunk_id = mine.chunk_id AND c.strategy = ? AND c.text_hash <> mine.text_hash)""",
                [model_name, prefix, strategy])
            # 2) 벡터가 없는 조각에 같은 해시의 벡터를 복사
            n = con.execute(
                """INSERT INTO chunk_embedding
                   SELECT c.chunk_id, ?, c.text_hash, s.dim, s.vector, now()
                   FROM chunk c JOIN _reuse_src s USING (text_hash)
                   WHERE c.strategy = ? AND c.rcept_no = ?
                     AND NOT EXISTS (SELECT 1 FROM chunk_embedding e WHERE e.chunk_id = c.chunk_id AND e.model_name = ?)""",
                [model_name, strategy, rcept_no, model_name]).fetchone()[0]
            con.execute("DROP TABLE _reuse_src")
            con.commit()
        except Exception:
            con.rollback()
            raise
        total += int(n or 0)
    return total


def prune_embeddings(con: duckdb.DuckDBPyConnection, model_name: str | None = None) -> int:
    """chunk 테이블에 더는 없는 chunk_id의 벡터를 지운다 (조각을 다시 자른 뒤 남는 옛 순번의 행). 지운 수를 돌려준다."""
    sql = "DELETE FROM chunk_embedding WHERE chunk_id NOT IN (SELECT chunk_id FROM chunk)"
    params: list = []
    if model_name:
        sql += " AND model_name = ?"
        params.append(model_name)
    return int(con.execute(sql, params).fetchone()[0] or 0)


def embed_chunks(con: duckdb.DuckDBPyConnection, embedder: Embedder, strategy: str, batch_size: int = 8,
                 limit: int | None = None, log=print) -> dict:
    """전략의 조각을 임베딩해 chunk_embedding에 넣는다. 먼저 글이 같은 벡터를 복사하고(reuse_embeddings), 남은 것만 계산한다.
    돌려주는 값: {"reused", "pending", "embedded", "seconds", "per_1000"}."""
    reused = reuse_embeddings(con, embedder.name, strategy)
    if reused:
        log(f"  글이 같은 벡터 복사 {reused:,}개 (chunk_id만 바뀐 조각)")
    todo = pending_chunks(con, embedder.name, strategy, limit)
    stats = {"model": embedder.name, "strategy": strategy, "reused": reused, "pending": len(todo), "embedded": 0, "seconds": 0.0, "per_1000": None}
    if not todo:
        return stats
    t0 = time.perf_counter()
    step = max(batch_size * 8, 256)  # 배치 몇 개마다 한 번씩 DB에 쓴다 (중간에 끊겨도 그만큼은 남는다). 배치가 작아도 DB 쓰기는 256개씩
    for start in range(0, len(todo), step):
        part = todo[start: start + step]
        t_part = time.perf_counter()
        vectors = embedder.encode([t[2] for t in part], batch_size=batch_size)
        ids = [t[0] for t in part]
        con.begin()
        try:
            con.execute("DELETE FROM chunk_embedding WHERE model_name = ? AND chunk_id IN (SELECT unnest(?::VARCHAR[]))", [embedder.name, ids])
            con.executemany("INSERT INTO chunk_embedding VALUES (?, ?, ?, ?, ?, now())",
                            [[cid, embedder.name, h, len(v), v] for (cid, h, _), v in zip(part, vectors)])
            con.commit()
        except Exception:
            con.rollback()
            raise
        stats["embedded"] += len(part)
        now = time.perf_counter()
        elapsed, recent = now - t0, (now - t_part) / len(part) * 1000
        log(f"  {stats['embedded']:,}/{len(todo):,}  {elapsed:,.0f}초  (1,000개당 누적 {elapsed / stats['embedded'] * 1000:,.1f}초, 최근 구간 {recent:,.1f}초)")
    stats["seconds"] = round(time.perf_counter() - t0, 1)
    stats["per_1000"] = round(stats["seconds"] / stats["embedded"] * 1000, 1)
    return stats


def embedding_stats(con: duckdb.DuckDBPyConnection) -> list[dict]:
    rows = con.execute(
        """SELECT e.model_name, c.strategy, count(*), any_value(e.dim), count(DISTINCT c.rcept_no),
                  sum(CASE WHEN e.text_hash <> c.text_hash THEN 1 ELSE 0 END)
           FROM chunk_embedding e JOIN chunk c USING (chunk_id) GROUP BY 1, 2 ORDER BY 1, 2"""
    ).fetchall()
    return [{"model": r[0], "strategy": r[1], "embedded": r[2], "dim": r[3], "documents": r[4], "stale": r[5]} for r in rows]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="chunk → chunk_embedding")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--model", required=True, help=" / ".join(MODELS))
    b.add_argument("--strategy", default="section_path")
    b.add_argument("--batch", type=int, default=8, help="GPU 배치 크기. 8GB에서 fp32는 8, fp16은 16까지 안전 (0009)")
    b.add_argument("--limit", type=int, help="앞에서 n개만 (시간 재기)")
    b.add_argument("--device", help="cuda / cpu (기본 자동)")
    b.add_argument("--fp16", action="store_true", help="16비트로 계산 (GPU에서 약 2배 빠름)")
    b.add_argument("--rebuild", action="store_true", help="이 모델의 임베딩을 지우고 전부 다시 (코드·프롬프트가 바뀌어 벡터가 달라질 때. 해시는 글만 보므로 자동으로 다시 하지 않는다)")
    sub.add_parser("stats")
    pr = sub.add_parser("prune", help="chunk에 더는 없는 chunk_id의 벡터 삭제")
    pr.add_argument("--model", help="이 모델만 (기본 전부)")
    args = ap.parse_args(argv)

    if args.cmd == "prune":
        with connect() as con:
            n = prune_embeddings(con, args.model)
        print(f"지운 벡터 {n:,}개 (chunk에 없는 chunk_id)")
        return 0

    if args.cmd == "build":
        embedder = LocalEmbedder(args.model, args.device, fp16=args.fp16)
        with connect() as con:
            print(f"모델 {args.model} ({embedder.spec.hf_id}, {embedder.dim}차원, {'fp16' if args.fp16 else 'fp32'}), 전략 {args.strategy}, 배치 {args.batch}"
                  f", 접두어 질문={embedder.query_prompt_name} 조각={embedder.doc_prompt_name}")
            if args.rebuild:
                con.execute("DELETE FROM chunk_embedding WHERE model_name = ?", [args.model])
                print(f"--rebuild: {args.model} 임베딩 삭제")
            stats = embed_chunks(con, embedder, args.strategy, args.batch, args.limit)
        print(stats)
        return 0
    with connect(read_only=True) as con:
        rows = embedding_stats(con)
    if not rows:
        print("임베딩이 없습니다. 먼저 build를 실행하세요.")
    for r in rows:
        print(f"{r['model']:<10}{r['strategy']:<14}{r['embedded']:>8,}개  {r['dim']}차원  보고서 {r['documents']}  해시 바뀐 것 {r['stale']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
