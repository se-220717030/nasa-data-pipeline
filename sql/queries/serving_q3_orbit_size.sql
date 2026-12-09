-- Q3: Do asteroids on smaller orbits have more listed Earth approaches?
-- Serving version. Grain of the answer: one row per tenth (decile) of semi-major axis, among asteroids with an
-- orbit and at least one Earth approach. Mean approaches per asteroid from its additive parts (SUM / COUNT).
WITH binned AS (
    SELECT semi_major_axis_au, n_earth,
           NTILE(10) OVER (ORDER BY semi_major_axis_au) AS a_decile
    FROM serving_asteroid
    WHERE has_orbit = 1 AND n_earth > 0 AND hazardous IS NOT NULL
)
SELECT a_decile,
       COUNT(*)                                   AS n_asteroids,
       ROUND(MIN(semi_major_axis_au), 3)          AS a_min_au,
       ROUND(MAX(semi_major_axis_au), 3)          AS a_max_au,
       SUM(n_earth)                               AS n_approaches,
       ROUND(1.0 * SUM(n_earth) / COUNT(*), 1)    AS mean_approaches_per_asteroid
FROM binned
GROUP BY a_decile
ORDER BY a_decile;
