"""notebooks/schema_diff.py: schema.sql CREATE만으로 만든 DB와 '옛 모양' DB를 비교하는 규칙 (DuckDB 메모리, 파일 없음)."""

import unittest

import duckdb

from notebooks.schema_diff import columns, create_only_sql, diff
from src.loaders.duckdb_store import SCHEMA_PATH


def fresh_columns() -> dict:
    con = duckdb.connect(":memory:")
    con.execute(create_only_sql(SCHEMA_PATH.read_text(encoding="utf-8")))
    return columns(con)


class SchemaDiffTest(unittest.TestCase):
    def test_create_only_strips_alter_lines(self):
        sql = create_only_sql(SCHEMA_PATH.read_text(encoding="utf-8"))
        self.assertNotIn("ALTER TABLE", sql.upper())
        self.assertIn("CREATE TABLE IF NOT EXISTS document", sql)

    def test_full_schema_equals_create_only(self):
        """schema.sql 전체(CREATE + ALTER)로 만든 새 DB는 CREATE만으로 만든 것과 같아야 한다 — ALTER가 새 파일에서 하는 일이 없다는 확인."""
        full = duckdb.connect(":memory:")
        full.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        lines, ok = diff(fresh_columns(), columns(full))
        self.assertTrue(ok, lines)
        self.assertTrue(all("같다" in ln for ln in lines), lines)

    def test_old_shape_is_reported(self):
        """옛 DB 흉내: executive에 valid_from_method가 남아 있고 person_id가 없다 → 남은 칸·빠진 칸, 판정은 '지우면 안 된다'."""
        fresh = fresh_columns()
        old = {t: dict(c) for t, c in fresh.items()}
        old["executive"].pop("person_id")
        old["executive"]["valid_from_method"] = ("VARCHAR", True, None)
        old["concurrent_position"]["is_officer"] = ("BOOLEAN", True, "true")  # ALTER로 더한 칸은 NOT NULL이 없다
        lines, ok = diff(fresh, old)
        self.assertFalse(ok)
        text = "\n".join(lines)
        self.assertIn("[executive] 빠진 칸 person_id", text)
        self.assertIn("[executive] 남은 칸 valid_from_method", text)
        self.assertIn("[concurrent_position] 다른 칸 is_officer: NULL 허용 예", text)
        self.assertIn("표 재생성", text)


if __name__ == "__main__":
    unittest.main()
