-- Q1: How much closer to Earth do hazardous asteroids typically come than the others?
-- Serving version. Grain of the answer: one row per hazard label. 384400 km = 1 lunar distance (LD).
-- The rules (identity, quality filter ok + unusual_*, past + predicted) are already applied in serving_asteroid.
-- SQLite has no MEDIAN: the middle row(s) of each label's ordered list, averaged when the count is even.
WITH ranked AS (
    SELECT hazardous,
           closest_earth_km / 384400.0 AS closest_ld,
           ROW_NUMBER() OVER (PARTITION BY hazardous ORDER BY closest_earth_km) AS rn,
           COUNT(*)     OVER (PARTITION BY hazardous)                          AS n
    FROM serving_asteroid
    WHERE closest_earth_km IS NOT NULL AND hazardous IS NOT NULL
)
SELECT hazardous, n, ROUND(AVG(closest_ld), 2) AS median_closest_ld
FROM ranked
WHERE rn IN ((n + 1) / 2, (n + 2) / 2)
GROUP BY hazardous, n
ORDER BY hazardous;
