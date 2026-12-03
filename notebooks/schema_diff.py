"""노트북의 data/dartkg.duckdb가 sql/schema.sql의 CREATE만으로 만든 새 DB와 같은 모양인지 본다 (읽기 전용).

왜: 옛 DB 파일에 칸을 더할 때 schema.sql에 임시로 두는 ALTER 줄은, 노트북 DB에 그 칸이 들어간 뒤 지워야 한다
(2026-12-03에 쌓여 있던 ALTER 구역을 이것으로 확인하고 비웠다). 지우기 전에 반드시 이것으로 확인한다 — 빠진 칸이 있는데
지우면 다음 connect()에서 그 칸을 더해 주지 않아 적재가 깨진다. ALTER가 하나도 없을 때는 "CREATE와 노트북 DB가 같은가"
점검이 된다.

    PYTHONPATH=. python notebooks/schema_diff.py

출력: 표마다 "빠진 칸"(새 DB에는 있는데 노트북 DB에 없음 → ALTER 아직 필요), "남은 칸"(노트북 DB에만 있음, 예: 옛 valid_from_method),
"다른 칸"(자료형·NOT NULL·기본값이 다름 → ALTER로는 못 맞춘다. 표를 다시 만들어야 같아짐). 마지막 줄이 판정.
"""

from __future__ import annotations

import duckdb

from src.loaders.duckdb_store import SCHEMA_PATH, connect


def create_only_sql(schema_sql: str) -> str:
    """schema.sql에서 호환용 ALTER 줄만 뺀다. 뷰는 CREATE의 칸으로 만들어지므로 그대로 둔다."""
    return "\n".join(line for line in schema_sql.splitlines() if not line.lstrip().upper().startswith("ALTER TABLE"))


def columns(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, tuple[str, bool, str | None]]]:
    """표 이름 → {칸 이름: (자료형, NULL 허용, 기본값)}. 뷰는 뺀다."""
    rows = con.execute(
        """SELECT c.table_name, c.column_name, c.data_type, c.is_nullable = 'YES', c.column_default
           FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name)
           WHERE t.table_type = 'BASE TABLE' AND c.table_schema = 'main'
           ORDER BY c.table_name, c.ordinal_position"""
    ).fetchall()
    out: dict[str, dict] = {}
    for table, col, dtype, nullable, default in rows:
        out.setdefault(table, {})[col] = (dtype, nullable, default)
    return out


def diff(fresh: dict, actual: dict) -> tuple[list[str], bool]:
    """표마다 빠진·남은·다른 칸을 글줄로. 두 번째 값은 'ALTER를 지워도 되는가'(빠진 칸·다른 자료형이 하나도 없음)."""
    lines, ok = [], True
    for table in sorted(set(fresh) | set(actual)):
        if table not in actual:
            lines.append(f"[{table}] 노트북 DB에 표가 없다 (connect()가 CREATE로 만들어 준다 — 문제 없음)")
            continue
        if table not in fresh:
            lines.append(f"[{table}] schema.sql에 없는 표가 노트북 DB에 있다 (옛 실험 표? 그대로 두어도 된다)")
            continue
        f, a = fresh[table], actual[table]
        missing = [c for c in f if c not in a]
        extra = [c for c in a if c not in f]
        changed = [(c, f[c], a[c]) for c in f if c in a and f[c] != a[c]]
        if not (missing or extra or changed):
            lines.append(f"[{table}] 같다 ({len(f)}칸)")
            continue
        for c in missing:
            ok = False
            lines.append(f"[{table}] 빠진 칸 {c} {f[c][0]} → ALTER 아직 필요")
        for c in extra:
            lines.append(f"[{table}] 남은 칸 {c} {a[c][0]} (노트북 DB에만 있음 → DROP COLUMN 줄이 아직 할 일이 있다)")
        for c, (ft, fn, fd), (at, an, ad) in changed:
            if ft != at:
                ok = False
            what = ", ".join(x for x in [
                f"자료형 {ft}≠{at}" if ft != at else "",
                f"NULL 허용 {'예' if an else '아니오'}(새 DB는 {'예' if fn else '아니오'})" if fn != an else "",
                f"기본값 {ad!r}(새 DB는 {fd!r})" if fd != ad else "",
            ] if x)
            lines.append(f"[{table}] 다른 칸 {c}: {what}" + ("" if ft != at else " — 값은 그대로 쓸 수 있다. 완전히 같게 하려면 표 재생성"))
    return lines, ok


def main() -> None:
    mem = duckdb.connect(":memory:")
    mem.execute(create_only_sql(SCHEMA_PATH.read_text(encoding="utf-8")))
    fresh = columns(mem)
    with connect(read_only=True) as con:
        actual = columns(con)
    lines, ok = diff(fresh, actual)
    print("\n".join(lines))
    print()
    print("판정: ALTER 줄을 지워도 된다 (빠진 칸 없음)" if ok else "판정: 아직 지우면 안 된다 — 위 '빠진 칸'·'자료형' 줄을 먼저 해결")


if __name__ == "__main__":
    main()
