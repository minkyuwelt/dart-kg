"""검색 결과 파일 두 개를 질문별로 비교한다 (`eval.run --retrieval-only`가 남긴 eval/results/*.json).

    python -m eval.compare                              # eval/results에서 가장 최근 두 파일 (앞 = 예전, 뒤 = 새것)
    python -m eval.compare 예전.json 새것.json            # 파일을 직접 고른다

왜: 섹션 hit@5가 0.729 → 0.688로 내려갔을 때(2026-11-27) 전체 숫자만 보고는 어느 질문이 떨어졌는지 알 수 없었다.
질문별로 맞춤 → 놓침(떨어짐), 놓침 → 맞춤(올라감), 순위만 바뀐 것을 나누고, 떨어진 질문은 예전·새 상위 5개
경로를 위아래로 찍어 무엇이 정답 조각 자리를 차지했는지 보여 준다. 마지막 줄에 그 질문들로 돌릴
`notebooks/rank_diag.py` 명령을 찍는다 (그쪽은 Neo4j·임베딩 모델이 필요하다).

파일만 읽는다. DB·Neo4j·API를 열지 않는다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from eval.run import RESULTS_DIR

METRICS = ("hit_doc", "hit_section")


def section_rank(q: dict) -> int | None:
    """첫 정답 섹션 조각의 순위. 결과 파일에는 역수(rr_section)만 있어 되돌린다 (0이면 못 찾음)."""
    rr = q.get("rr_section") or 0
    return round(1 / rr) if rr else None


def compare_runs(old: dict, new: dict) -> dict:
    """질문 id로 맞춰 바뀐 것을 나눈다.

    dropped/raised: 지표(hit_doc·hit_section)가 1→0 / 0→1이 된 질문 — {id, metric, question, old_rank, new_rank, old_top, new_top}
    rank_changed: 섹션 hit은 그대로인데 섹션 순위가 바뀐 질문 — {id, old_rank, new_rank}
    only_old/only_new: 한쪽 파일에만 있는 질문 id (질문 세트가 달라진 경우)
    """
    a = {q["id"]: q for q in old["questions"]}
    b = {q["id"]: q for q in new["questions"]}
    out = {"dropped": [], "raised": [], "rank_changed": [],
           "only_old": sorted(a.keys() - b.keys()), "only_new": sorted(b.keys() - a.keys())}
    for qid in sorted(a.keys() & b.keys()):
        qa, qb = a[qid], b[qid]
        moved = False
        for m in METRICS:
            if qa[m] == qb[m]:
                continue
            moved = True
            out["dropped" if qa[m] > qb[m] else "raised"].append({
                "id": qid, "metric": m, "question": qb["question"],
                "old_rank": section_rank(qa), "new_rank": section_rank(qb),
                "old_top": qa.get("top", []), "new_top": qb.get("top", []),
            })
        if not moved and section_rank(qa) != section_rank(qb):
            out["rank_changed"].append({"id": qid, "old_rank": section_rank(qa), "new_rank": section_rank(qb)})
    return out


def latest_two(results_dir: Path = RESULTS_DIR) -> list[Path]:
    """검색 전용 결과(질문별 'questions' 칸이 있는 파일) 중 이름순 마지막 두 개. 이름이 날짜_시각으로 시작해 이름순 = 시간순."""
    files = []
    for p in sorted(results_dir.glob("*.json")):
        try:
            if "questions" in json.loads(p.read_text(encoding="utf-8")):
                files.append(p)
        except (json.JSONDecodeError, OSError):
            continue
    return files[-2:]


def _rank(r: int | None) -> str:
    return f"{r}등" if r else "못 찾음"


def _top_lines(top: list[dict]) -> list[str]:
    return [f"{i}. {t['rcept_no']} {t['path']}" for i, t in enumerate(top, 1)] or ["(없음)"]


def print_comparison(old: dict, new: dict, diff: dict) -> None:
    def overall(r):
        o = r.get("overall", {})
        return f"공시 {o.get('hit_doc', 0):.3f}, 섹션 {o.get('hit_section', 0):.3f} ({o.get('n', 0)}개)"

    print(f"예전: {overall(old)}  [{old.get('config', {}).get('run_at', '?')}]")
    print(f"새것: {overall(new)}  [{new.get('config', {}).get('run_at', '?')}]")
    if old.get("config", {}).get("retriever") != new.get("config", {}).get("retriever"):
        print(f"!! 검색 방식이 다릅니다: {old.get('config', {}).get('retriever')} ↔ {new.get('config', {}).get('retriever')}")
    for key, label in (("only_old", "예전에만 있는 질문"), ("only_new", "새것에만 있는 질문")):
        if diff[key]:
            print(f"{label}: {', '.join(diff[key])}")

    name = {"hit_doc": "공시", "hit_section": "섹션"}
    print(f"\n## 떨어진 질문 {len(diff['dropped'])}개")
    for d in diff["dropped"]:
        print(f"\n### {d['id']} ({name[d['metric']]} 놓침, 섹션 {_rank(d['old_rank'])} → {_rank(d['new_rank'])}) {d['question']}")
        # 한글 폭 때문에 좌우로 나란히 찍으면 줄이 어긋난다 → 위아래로
        for label, top in (("예전 상위", d["old_top"]), ("새 상위", d["new_top"])):
            print(f"  {label}")
            for line in _top_lines(top):
                print(f"    {line}")

    print(f"\n## 올라간 질문 {len(diff['raised'])}개")
    for d in diff["raised"]:
        print(f"  {d['id']} ({name[d['metric']]}) 섹션 {_rank(d['old_rank'])} → {_rank(d['new_rank'])} {d['question']}")

    print(f"\n## 맞춤·놓침은 그대로, 섹션 순위만 바뀐 질문 {len(diff['rank_changed'])}개")
    for d in diff["rank_changed"]:
        print(f"  {d['id']} {_rank(d['old_rank'])} → {_rank(d['new_rank'])}")

    ids = sorted({d["id"] for d in diff["dropped"]})
    if ids:
        print(f"\n다음: PYTHONPATH=. python notebooks/rank_diag.py {' '.join(ids)}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="검색 결과 파일 두 개를 질문별로 비교")
    ap.add_argument("files", nargs="*", type=Path, help="예전 결과, 새 결과 (생략하면 eval/results의 가장 최근 두 개)")
    args = ap.parse_args(argv)
    files = args.files or latest_two()
    if len(files) != 2:
        print(f"비교할 결과 파일이 두 개 필요합니다 (찾은 것 {len(files)}개). python -m eval.run --retrieval-only로 먼저 만드세요.")
        return 1
    old, new = (json.loads(p.read_text(encoding="utf-8")) for p in files)
    if "questions" not in old or "questions" not in new:
        print("검색 전용 결과 파일(--retrieval-only)만 비교할 수 있습니다. LLM 결과 파일에는 질문별 검색 지표가 없습니다.")
        return 1
    print(f"예전 파일: {files[0].name}\n새 파일:   {files[1].name}\n")
    print_comparison(old, new, compare_runs(old, new))
    return 0


if __name__ == "__main__":
    sys.exit(main())
