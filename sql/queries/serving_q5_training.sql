-- Q5 (for M7): one row per asteroid that can be modelled: label present, orbit known, coverage rule met.
-- Grain: one row per resolved asteroid. Features exclude H, MOID and diameter, which define the label (M4, leakage);
-- closest_earth_km is returned only as a check column, not as a feature (it is bounded below by MOID).
SELECT asteroid_key, hazardous, orbit_class, eccentricity, inclination_deg, semi_major_axis_au, perihelion_au,
       n_earth, n_earth_past, listing_limit_au,
       sum_earth_velocity_km_s / n_earth_velocity AS mean_earth_velocity_km_s,
       closest_earth_km
FROM serving_asteroid
WHERE hazardous IS NOT NULL AND has_orbit = 1 AND is_covered = 1;
