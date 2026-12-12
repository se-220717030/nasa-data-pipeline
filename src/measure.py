from pathlib import Path
import sqlite3
import statistics
import time

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "asteroids.db"
QUERY_DIR = ROOT / "sql" / "queries"
REPEATS = 5


def main():
    if not DB_PATH.exists():
        raise FileNotFoundError(DB_PATH)

    query_files = sorted(QUERY_DIR.glob("serving_q*.sql"))

    if len(query_files) != 5:
        raise RuntimeError(f"Expected 5 queries, found {len(query_files)}")

    uri = DB_PATH.resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    con.execute("PRAGMA query_only = ON")

    try:
        print("=" * 72)
        print("NASA DATA PIPELINE - PHYSICAL DESIGN MEASUREMENTS")
        print("=" * 72)

        print(f"Database: {DB_PATH}")
        print(f"File size: {DB_PATH.stat().st_size:,} bytes")
        print(f"File size: {DB_PATH.stat().st_size / (1024**2):.3f} MiB")

        page_count = con.execute("PRAGMA page_count").fetchone()[0]
        page_size = con.execute("PRAGMA page_size").fetchone()[0]
        freelist = con.execute("PRAGMA freelist_count").fetchone()[0]

        print(f"Page count: {page_count:,}")
        print(f"Page size: {page_size:,} bytes")
        print(f"Freelist pages: {freelist:,}")

        print("\n" + "=" * 72)
        print("ALL DATABASE TABLES AND ROW COUNTS")
        print("=" * 72)

        objects = con.execute("""
            SELECT type, name
            FROM sqlite_master
            WHERE type IN ('table', 'view')
              AND name NOT LIKE 'sqlite_%'
            ORDER BY type, name
        """).fetchall()

        for obj_type, name in objects:
            count = con.execute(
                f'SELECT COUNT(*) FROM "{name}"'
            ).fetchone()[0]

            print(f"{obj_type.upper():5} | {name:30} | {count:>12,} rows")

        print("\n" + "=" * 72)
        print("SERVING TABLE INDEXES")
        print("=" * 72)

        for table in ("serving_asteroid", "serving_earth_decade"):
            print(f"\n{table}:")
            indexes = con.execute(
                f'PRAGMA index_list("{table}")'
            ).fetchall()

            if not indexes:
                print("  No indexes")

            for index in indexes:
                print(f"  {index}")

        print("\n" + "=" * 72)
        print("QUERY PLANS AND PERFORMANCE")
        print("=" * 72)

        for path in query_files:
            sql = path.read_text(encoding="utf-8-sig").strip()

            print(f"\n{'=' * 72}")
            print(f"QUERY: {path.name}")
            print("=" * 72)

            plan = con.execute(
                "EXPLAIN QUERY PLAN\n" + sql
            ).fetchall()

            print("\nEXPLAIN QUERY PLAN:")
            for row in plan:
                print(f"  {row[0]} | {row[1]} | {row[2]} | {row[3]}")

            # Warm-up run
            rows = con.execute(sql).fetchall()
            result_count = len(rows)
            del rows

            timings = []

            for _ in range(REPEATS):
                start = time.perf_counter()
                rows = con.execute(sql).fetchall()
                elapsed = (time.perf_counter() - start) * 1000
                timings.append(elapsed)
                del rows

            print("\nPERFORMANCE:")
            print(f"  Result rows: {result_count:,}")
            print("  Five runs (ms):")
            print("  " + ", ".join(f"{t:.3f}" for t in timings))
            print(f"  Median: {statistics.median(timings):.3f} ms")

        print("\n" + "=" * 72)
        print("MEASUREMENTS COMPLETED")
        print("Database connection: READ ONLY")
        print("=" * 72)

    finally:
        con.close()


if __name__ == "__main__":
    main()
