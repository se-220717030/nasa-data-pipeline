-- Q2: Is the gap the same within each orbit class (Apollo, Amor, Aten, Atira)?
-- Serving version. Grain of the answer: one row per orbit class and hazard label.
-- Includes the M4 coverage rule as a column: the median is given for all asteroids and for is_covered = 1.
WITH ranked AS (
    SELECT orbit_class, hazardous, is_covered,
           closest_earth_km / 384400.0 AS closest_ld,
           ROW_NUMBER() OVER (PARTITION BY orbit_class, hazardous ORDER BY closest_earth_km) AS rn,
           COUNT(*)     OVER (PARTITION BY orbit_class, hazardous)                          AS n
    FROM serving_asteroid
    WHERE closest_earth_km IS NOT NULL AND hazardous IS NOT NULL AND has_orbit = 1
)
SELECT orbit_class, hazardous, n, ROUND(AVG(closest_ld), 2) AS median_closest_ld,
       (SELECT COUNT(*) FROM serving_asteroid s
        WHERE s.orbit_class = r.orbit_class AND s.hazardous = r.hazardous
          AND s.closest_earth_km IS NOT NULL AND s.is_covered = 1) AS n_covered
FROM ranked AS r
WHERE rn IN ((n + 1) / 2, (n + 2) / 2)
GROUP BY orbit_class, hazardous, n
ORDER BY orbit_class, hazardous;
