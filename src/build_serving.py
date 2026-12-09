"""Cleaned core tables -> serving layer (sql/serving_schema.sql).

    python src/build_serving.py [--run-time 2026-11-20T08:10Z]

A pipeline step: run_pipeline.py runs it after clean.py and before validate.py, as its own process, and logs it
in pipeline_run. It reads only the cleaned core tables (asteroid_clean, orbit_clean, approach_clean, plus names
and ids from asteroids) and never the raw files, the API or a notebook.

Every run drops and recreates the serving tables inside ONE transaction (BEGIN ... COMMIT): if anything fails,
including the reconciliation checks at the end, the transaction is rolled back and the previous serving tables
stay as they were. The build makes no time-based decision of its own: past / predicted comes from clean.py's
timing_flag, which already uses the run time, so two runs with the same --run-time on the same raw data give
identical tables. Last line: SUMMARY ... (written to the run log by the runner).
"""
import sqlite3
import sys
import time

from db import DB_PATH, PROJECT_ROOT as ROOT, connect, format_run_time, run_time_from_args

SCHEMA = ROOT / "sql" / "serving_schema.sql"

# ---- constants (each justified in docs/design.md, section 2)
AU_KM = 149_597_870.7          # km in one astronomical unit (IAU 2012)
MIN_EARTH_APPROACHES = 3       # M4 coverage rule (eda_report.md section 4): a minimum over 1-2 listed passes says
                               # more about which passes were listed than about the orbit
LISTING_CUTOFF_AU = 0.2005     # NASA lists Earth approaches to 0.2 AU or 0.5 AU (M3 I-13, M4 F-05); a farthest pass at
                               # or below 0.2 AU (+0.25% rounding room, as in M4) means the 0.2 AU list
FIRST_FULL_DECADE = 1900       # NASA's window is 1900-01-01 .. 2200-12-31 (M4 section 5): the 1890s hold one boundary
LAST_FULL_DECADE = 2190        # row and the 2200s one year, so only 1900 .. 2190 are complete decades

DROP = [  # serving tables only; the M2 and M3 tables are never dropped or changed
    "DROP TABLE IF EXISTS serving_earth_decade",
    "DROP TABLE IF EXISTS serving_asteroid",
]

INSERT_ASTEROID = """
WITH earth AS (            -- one row per asteroid: its Earth approaches, quality filter ok + unusual_*
    SELECT p.asteroid_key,
           COUNT(*)                                                               AS n_earth,
           SUM(p.timing_flag = 'past')                                            AS n_past,
           SUM(p.timing_flag = 'predicted')                                       AS n_predicted,
           SUM(p.miss_distance_km_flag LIKE 'unusual%')                           AS n_unusual,
           MIN(p.miss_distance_km)                                                AS closest_km,
           MIN(CASE WHEN p.miss_distance_km_flag = 'ok' THEN p.miss_distance_km END) AS closest_ok_km,
           MIN(CASE WHEN p.timing_flag = 'past' THEN p.miss_distance_km END)      AS closest_past_km,
           MAX(p.miss_distance_km)                                                AS farthest_km,
           TOTAL(p.relative_velocity_km_s)                                        AS sum_velocity,
           COUNT(p.relative_velocity_km_s)                                        AS n_velocity
    FROM approach_clean AS p
    WHERE p.orbiting_body = 'Earth'
      AND p.miss_distance_km IS NOT NULL      -- missing_* and invalid_* are NULL in the cleaned layer
    GROUP BY p.asteroid_key
)
INSERT INTO serving_asteroid (
    asteroid_key, source_id, name, hazardous, hazardous_flag, is_sentry_object,
    absolute_magnitude_h, moid_au,
    has_orbit, orbit_class, eccentricity, inclination_deg, semi_major_axis_au, perihelion_au,
    semi_major_axis_flag, inclination_flag,
    n_earth, n_earth_past, n_earth_predicted, n_earth_unusual,
    closest_earth_km, closest_earth_ok_km, closest_earth_past_km, farthest_earth_km,
    sum_earth_velocity_km_s, n_earth_velocity,
    is_covered, listing_limit_au, approach_coverage)
SELECT c.asteroid_key, a.source_id, a.name, c.is_potentially_hazardous, c.is_potentially_hazardous_flag,
       a.is_sentry_object,
       c.absolute_magnitude_h, o.minimum_orbit_intersection,
       o.asteroid_key IS NOT NULL, o.orbit_class_type, o.eccentricity, o.inclination, o.semi_major_axis,
       o.semi_major_axis * (1 - o.eccentricity),
       o.semi_major_axis_flag, o.inclination_flag,
       COALESCE(e.n_earth, 0), COALESCE(e.n_past, 0), COALESCE(e.n_predicted, 0), COALESCE(e.n_unusual, 0),
       e.closest_km, e.closest_ok_km, e.closest_past_km, e.farthest_km,
       COALESCE(e.sum_velocity, 0.0), COALESCE(e.n_velocity, 0),
       COALESCE(e.n_earth, 0) >= :min_approaches,
       CASE WHEN e.farthest_km IS NULL THEN NULL
            WHEN e.farthest_km <= :listing_cutoff_km THEN 0.2 ELSE 0.5 END,
       c.approach_coverage
FROM asteroid_clean AS c
JOIN asteroids AS a       ON a.asteroid_key = c.asteroid_key
LEFT JOIN orbit_clean AS o ON o.asteroid_key = c.asteroid_key
LEFT JOIN earth AS e      ON e.asteroid_key = c.asteroid_key
WHERE c.identity_flag = 'ok'                  -- the grain: resolved asteroids (duplicate ids counted once)
"""

INSERT_DECADE = """
INSERT INTO serving_earth_decade (
    decade, hazardous, timing, n_approaches, n_unusual, sum_miss_km, min_miss_km,
    sum_velocity_km_s, n_velocity, is_complete_decade)
SELECT decade, hazardous, timing, COUNT(*), SUM(unusual), TOTAL(miss_km), MIN(miss_km),
       TOTAL(velocity), COUNT(velocity),
       decade BETWEEN :first_full_decade AND :last_full_decade
FROM (
    SELECT CAST(strftime('%Y', p.epoch_date_close_approach / 1000.0, 'unixepoch') AS INTEGER) / 10 * 10 AS decade,
           c.is_potentially_hazardous           AS hazardous,
           p.timing_flag                        AS timing,
           p.miss_distance_km_flag LIKE 'unusual%' AS unusual,
           p.miss_distance_km                   AS miss_km,
           p.relative_velocity_km_s             AS velocity
    FROM approach_clean AS p
    JOIN asteroid_clean AS c ON c.asteroid_key = p.asteroid_key
    WHERE p.orbiting_body = 'Earth'
      AND p.miss_distance_km IS NOT NULL
      AND c.identity_flag = 'ok'
      AND c.is_potentially_hazardous IS NOT NULL
)
GROUP BY decade, hazardous, timing
"""

# Reconciliation inside the transaction: (name, got, expected). A mismatch rolls the build back.
RECONCILE = [
    ("serving_asteroid rows = resolved asteroids",
     "SELECT COUNT(*) FROM serving_asteroid",
     "SELECT COUNT(*) FROM asteroid_clean WHERE identity_flag = 'ok'"),
    ("serving_asteroid n_earth = Earth approaches of resolved asteroids",
     "SELECT TOTAL(n_earth) FROM serving_asteroid",
     """SELECT COUNT(*) FROM approach_clean AS p JOIN asteroid_clean AS c ON c.asteroid_key = p.asteroid_key
        WHERE p.orbiting_body = 'Earth' AND p.miss_distance_km IS NOT NULL AND c.identity_flag = 'ok'"""),
    ("serving_earth_decade n_approaches = labelled asteroids' n_earth",
     "SELECT TOTAL(n_approaches) FROM serving_earth_decade",
     "SELECT TOTAL(n_earth) FROM serving_asteroid WHERE hazardous IS NOT NULL"),
    ("past + predicted = all, per asteroid (rows that disagree)",
     "SELECT COUNT(*) FROM serving_asteroid WHERE n_earth_past + n_earth_predicted <> n_earth",
     "SELECT 0"),
]
COUNT_SQL = {
    "serving_asteroid": "SELECT COUNT(*) FROM serving_asteroid",
    "serving_earth_decade": "SELECT COUNT(*) FROM serving_earth_decade",
}


def statements(path):
    """The schema file split into complete statements (they must run one by one inside our transaction:
    executescript() would commit first)."""
    buf, out = "", []
    for line in path.read_text(encoding="utf-8").splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip() and not all(l.strip().startswith("--") or not l.strip() for l in buf.splitlines()):
        raise ValueError(f"{path.name}: incomplete statement at the end")
    return out


def build(con):
    params_asteroid = {"min_approaches": MIN_EARTH_APPROACHES, "listing_cutoff_km": LISTING_CUTOFF_AU * AU_KM}
    params_decade = {"first_full_decade": FIRST_FULL_DECADE, "last_full_decade": LAST_FULL_DECADE}
    for sql in DROP:
        con.execute(sql)
    for sql in statements(SCHEMA):
        con.execute(sql)
    con.execute(INSERT_ASTEROID, params_asteroid)
    con.execute(INSERT_DECADE, params_decade)
    results = []
    for name, got_sql, expected_sql in RECONCILE:
        got, expected = con.execute(got_sql).fetchone()[0], con.execute(expected_sql).fetchone()[0]
        results.append((name, got, expected))
    return results


def main():
    run_time = run_time_from_args()  # accepted from the runner; the build itself makes no time-based decision
    print(f"run time: {format_run_time(run_time)} (past / predicted comes from clean.py's timing_flag)")
    started = time.perf_counter()
    con = connect(DB_PATH)
    con.isolation_level = None  # explicit BEGIN / COMMIT: DROP, CREATE and INSERT are one transaction
    ok, counts, error = False, {}, None
    try:
        con.execute("BEGIN")
        results = build(con)
        for name, got, expected in results:
            print(f"  {'OK    ' if got == expected else 'FAILED'} {name}: {got:,.0f} (expected {expected:,.0f})")
        if any(got != expected for _, got, expected in results):
            raise RuntimeError("reconciliation failed; the previous serving tables are kept")
        counts = {t: con.execute(sql).fetchone()[0] for t, sql in COUNT_SQL.items()}
        con.execute("COMMIT")
        ok = True
    except Exception as exc:  # roll back, report, exit 1 (the runner stops here)
        if con.in_transaction:
            con.execute("ROLLBACK")
        error = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: {error}")
    finally:
        con.close()

    seconds = time.perf_counter() - started
    for table, n in counts.items():
        print(f"{table}: {n:,} rows")
    print("STATUS: COMPLETE" if ok else "STATUS: FAILED (rolled back)")
    if ok:
        print(f"SUMMARY serving_asteroid={counts['serving_asteroid']} "
              f"serving_earth_decade={counts['serving_earth_decade']} seconds={seconds:.2f} ok=1")
    else:
        print(f"SUMMARY error={error!r} ok=0")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
