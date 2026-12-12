-- Q1, core version (as in M4): the same answer computed from the cleaned core tables, with every rule repeated
-- in the query. Kept to show, side by side with serving_q1_gap.sql, that the rules moved into the build.
WITH earth AS (
    SELECT c.asteroid_key, c.is_potentially_hazardous AS hazardous, MIN(p.miss_distance_km) AS closest_km
    FROM asteroid_clean AS c
    JOIN approach_clean AS p ON p.asteroid_key = c.asteroid_key
    WHERE p.orbiting_body = 'Earth'
      AND c.identity_flag = 'ok'                          -- identity rule
      AND c.is_potentially_hazardous IS NOT NULL          -- label present
      AND p.miss_distance_km IS NOT NULL                  -- quality: ok + unusual_* (invalid/missing are NULL)
    GROUP BY c.asteroid_key, c.is_potentially_hazardous
),
ranked AS (
    SELECT hazardous, closest_km / 384400.0 AS closest_ld,
           ROW_NUMBER() OVER (PARTITION BY hazardous ORDER BY closest_km) AS rn,
           COUNT(*)     OVER (PARTITION BY hazardous)                    AS n
    FROM earth
)
SELECT hazardous, n, ROUND(AVG(closest_ld), 2) AS median_closest_ld
FROM ranked
WHERE rn IN ((n + 1) / 2, (n + 2) / 2)
GROUP BY hazardous, n
ORDER BY hazardous;
