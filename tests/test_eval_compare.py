"""검색 결과 비교(eval.compare) 테스트: 파일 두 개만 읽는다. DB·Neo4j·API 없음."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from eval.compare import compare_runs, latest_two, main, section_rank


def q(qid, hit_doc=1, hit_section=1, rank=1, top=None):
    return {"id": qid, "question": f"{qid} 질문", "hit_doc": hit_doc, "hit_section": hit_section,
            "rr_doc": 1.0 if hit_doc else 0.0, "rr_section": (1 / rank) if rank else 0.0,
            "top": top or [{"rcept_no": "R1", "path": "사업의 내용", "score": 1.0}]}


def run(*questions, hit_section=0.5):
    return {"overall": {"n": len(questions), "hit_doc": 1.0, "hit_section": hit_section},
            "config": {"retriever": "graph:hybrid", "run_at": "2026-11-27T11:00:00"}, "questions": list(questions)}


class CompareRunsTest(unittest.TestCase):
    def test_section_rank_from_reciprocal(self):
        self.assertEqual(section_rank({"rr_section": 1 / 3}), 3)
        self.assertIsNone(section_rank({"rr_section": 0.0}))

    def test_splits_dropped_raised_and_rank_only(self):
        old = run(q("d001", rank=2), q("d002", hit_section=0, rank=None), q("d003", rank=1), q("d004", rank=1), q("d009"))
        new = run(q("d001", hit_section=0, rank=None, top=[{"rcept_no": "R2", "path": "연혁", "score": 0.9}]),
                  q("d002", rank=4), q("d003", rank=3), q("d004", rank=1), q("d010"))
        diff = compare_runs(old, new)
        self.assertEqual([(d["id"], d["metric"], d["old_rank"], d["new_rank"]) for d in diff["dropped"]], [("d001", "hit_section", 2, None)])
        self.assertEqual(diff["dropped"][0]["new_top"][0]["path"], "연혁")
        self.assertEqual([d["id"] for d in diff["raised"]], ["d002"])
        self.assertEqual(diff["rank_changed"], [{"id": "d003", "old_rank": 1, "new_rank": 3}])
        self.assertEqual((diff["only_old"], diff["only_new"]), (["d009"], ["d010"]))

    def test_doc_and_section_both_dropped(self):
        diff = compare_runs(run(q("d001")), run(q("d001", hit_doc=0, hit_section=0, rank=None)))
        self.assertEqual([d["metric"] for d in diff["dropped"]], ["hit_doc", "hit_section"])


class CompareFilesTest(unittest.TestCase):
    def test_latest_two_skips_llm_results_and_prints_rank_diag(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "20261127_1100_a.json").write_text(json.dumps(run(q("d001"), q("d002"))), encoding="utf-8")
            (d / "20261127_1500_llm.json").write_text(json.dumps({"config": {}, "rows": []}), encoding="utf-8")
            (d / "20261127_1704_b.json").write_text(json.dumps(run(q("d001", hit_section=0, rank=None), q("d002", hit_section=0, rank=None))), encoding="utf-8")
            files = latest_two(d)
            self.assertEqual([p.name for p in files], ["20261127_1100_a.json", "20261127_1704_b.json"])
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(main([str(p) for p in files]), 0)
            out = buf.getvalue()
            self.assertIn("떨어진 질문 2개", out)
            self.assertIn("PYTHONPATH=. python notebooks/rank_diag.py d001 d002", out)

    def test_rejects_llm_result_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
            a.write_text(json.dumps(run(q("d001"))), encoding="utf-8")
            b.write_text(json.dumps({"rows": []}), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(a), str(b)]), 1)


if __name__ == "__main__":
    unittest.main()
