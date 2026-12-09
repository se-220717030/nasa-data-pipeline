-- NASA Near-Earth Asteroid Data Pipeline
-- M6: the serving layer. Built by src/build_serving.py from the cleaned core tables
-- (asteroid_clean, orbit_clean, approach_clean), after clean.py and before validate.py,
-- dropped and recreated inside one transaction on every run. Design and reasons: docs/design.md.
--
-- Rules applied once, here, instead of in every query (docs/design.md, section 1):
--   identity     duplicate NASA ids are counted once (asteroid_clean.identity_flag = 'ok')
--   quality      miss distance: ok + unusual_* (M4 KEY_FILTER); a strict ok-only minimum is kept alongside
--   clock        UTC; past / predicted from clean.py's timing_flag, which uses the pipeline's --run-time
--   coverage     columns, never filters: is_covered (>= 3 Earth approaches, M4 rule), listing_limit_au,
--                is_complete_decade
--   label        NASA's label as cleaned, with its M3 flag (label_rule_mismatch) next to it
-- Means are stored as their additive parts (a sum and a count); minimums are stored as minimums.
-- No statement here or in the build formats a value into SQL.

-- 1. One row per resolved asteroid (5,030 on the 2026-10-17 data).
CREATE TABLE serving_asteroid (
    -- grain: one row per resolved asteroid (asteroid_clean rows with identity_flag = 'ok')
    asteroid_key            INTEGER PRIMARY KEY REFERENCES asteroids (asteroid_key),
    source_id               TEXT NOT NULL,
    name                    TEXT NOT NULL,

    -- the label and its quality flag
    hazardous               INTEGER CHECK (hazardous IN (0, 1)),
    hazardous_flag          TEXT NOT NULL,          -- ok · label_rule_mismatch · unchecked_no_orbit · missing_not_reported
    is_sentry_object        INTEGER CHECK (is_sentry_object IN (0, 1)),

    -- label inputs: they DEFINE the label (H <= 22.0 and MOID <= 0.05 AU); never a model feature (M4, leakage)
    absolute_magnitude_h    REAL,
    moid_au                 REAL,

    -- orbit (NULL for the asteroids that came only from a feed file and have no orbit row)
    has_orbit               INTEGER NOT NULL CHECK (has_orbit IN (0, 1)),
    orbit_class             TEXT,                   -- NASA's orbit_class_type: APO, AMO, ATE, IEO
    eccentricity            REAL,
    inclination_deg         REAL,
    semi_major_axis_au      REAL,
    perihelion_au           REAL,                   -- a (1 - e)
    semi_major_axis_flag    TEXT,                   -- ok · unusual_high · unusual_low · ...
    inclination_flag        TEXT,

    -- Earth approaches, quality filter ok + unusual_* (M4 KEY_FILTER), past + predicted
    n_earth                 INTEGER NOT NULL,       -- additive
    n_earth_past            INTEGER NOT NULL,       -- additive
    n_earth_predicted       INTEGER NOT NULL,       -- additive
    n_earth_unusual         INTEGER NOT NULL,       -- additive: approaches whose miss distance is flagged unusual_*
    closest_earth_km        REAL,                   -- MIN over the asteroid's approaches: re-aggregate with MIN, never AVG
    closest_earth_ok_km     REAL,                   -- MIN with the strict filter (miss distance flag ok only)
    closest_earth_past_km   REAL,                   -- MIN over past approaches only
    farthest_earth_km       REAL,                   -- MAX: gives the listing limit
    sum_earth_velocity_km_s REAL,                   -- additive part of the mean velocity
    n_earth_velocity        INTEGER NOT NULL,       -- additive part of the mean velocity (non-NULL velocities)

    -- coverage as columns, not filters
    is_covered              INTEGER NOT NULL CHECK (is_covered IN (0, 1)),     -- n_earth >= 3 (M4 coverage rule)
    listing_limit_au        REAL CHECK (listing_limit_au IN (0.2, 0.5)),     -- NASA's undocumented cut-off (M3 I-13)
    approach_coverage       TEXT NOT NULL           -- earth_approaches · no_earth_approach · no_approach_in_source
) STRICT;

-- 2. One row per decade of the approach date, hazard label and timing.
CREATE TABLE serving_earth_decade (
    -- grain: one row per decade (UTC year of the approach // 10 * 10), hazard label and timing (past or predicted),
    --        counting the Earth approaches of resolved, labelled asteroids
    decade                  INTEGER NOT NULL,       -- 1890 ... 2200
    hazardous               INTEGER NOT NULL CHECK (hazardous IN (0, 1)),
    timing                  TEXT NOT NULL CHECK (timing IN ('past', 'predicted')),
    n_approaches            INTEGER NOT NULL,       -- additive
    n_unusual               INTEGER NOT NULL,       -- additive
    sum_miss_km             REAL NOT NULL,          -- additive part of the mean miss distance
    min_miss_km             REAL NOT NULL,          -- re-aggregate with MIN
    sum_velocity_km_s       REAL NOT NULL,          -- additive part of the mean velocity
    n_velocity              INTEGER NOT NULL,       -- additive
    is_complete_decade      INTEGER NOT NULL CHECK (is_complete_decade IN (0, 1)),
                                                    -- 0 for 1890s and 2200s: NASA's window is 1900-01-01 .. 2200-12-31
    PRIMARY KEY (decade, hazardous, timing)
) STRICT;
