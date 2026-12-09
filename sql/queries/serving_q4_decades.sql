-- Q4: How are listed Earth approaches spread over NASA's 1900-2200 window, and how much of it is prediction?
-- Serving version. Grain of the answer: one row per decade and timing (past or predicted), both labels together.
-- serving_earth_decade is one row per decade, label and timing; its additive parts are summed over the label,
-- and the mean miss distance is recomputed from SUM(sum) / SUM(count), never as a mean of means.
SELECT decade, timing,
       SUM(n_approaches)                                         AS n_approaches,
       ROUND(SUM(sum_miss_km) / SUM(n_approaches) / 384400.0, 1) AS mean_miss_ld,
       ROUND(MIN(min_miss_km) / 384400.0, 3)                     AS closest_ld,
       MIN(is_complete_decade)                                   AS is_complete_decade
FROM serving_earth_decade
GROUP BY decade, timing
ORDER BY decade, timing;
