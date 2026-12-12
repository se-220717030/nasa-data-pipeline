# Serving Layer Design — NASA Near-Earth Asteroid Hazard Analysis

**Milestone:** M6 (STORE, revisited) · **Team:** Burak Avşar · Rana Yalçın · Elif Şahin

| Section | Owner |
|---|---|
| 1. Questions · 2. Design | Burak Avşar |
| 3. History · 4. Physical design | Kişi 2 |
| 5. Validation | Kişi 3 |
| 6. Limitations | Everyone |

Rebuild and measure from the repository root:

```bash
python src/run_pipeline.py --skip-ingest
python src/measure.py
python src/compare_snapshots.py
```

**Version note.** The analytical answers in Sections 1–2 are the original 2026-10-17 baseline. Current physical measurements in Section 4 are from the 2026-12-12 build. These are different data snapshots and are labelled separately below.

---

## 1. The questions

The five questions come from the M4 report; Q5 defines the data M7 will use for training.

| # | Question | Core rules |
|---|---|---|
| Q1 | How much closer to Earth do potentially hazardous asteroids typically come than the others? | Resolved identity; label present; miss-distance flags `ok` + `unusual_*`; UTC; past + predicted. |
| Q2 | Is the gap the same within Apollo, Amor, Aten and Atira orbit classes? | Q1 rules plus orbit class. |
| Q3 | Do asteroids on smaller orbits have more listed Earth approaches? | Q1 rules; collapse approaches to one row per asteroid before counting. |
| Q4 | How are Earth approaches distributed across NASA's 1900–2200 window, and how much is predicted? | Resolved and labelled asteroids; UTC event year; past/predicted; incomplete edge decades. |
| Q5 | Which asteroids and features can M7 use to learn the hazard label? | Q1–Q3 rules; known orbit; at least 3 Earth approaches; exclude H, MOID and diameter from model features (label leakage). |

Q1–Q3 and Q5 analyse asteroids, not individual approaches. Their repeated identity, quality and timing rules are therefore applied once in `serving_asteroid`. Q4 has a different time-based grain and uses `serving_earth_decade`. No question needs weekdays, holidays or seasons, so a date dimension is not required.

| # | Core query | Serving query | Result on 2026-10-17 baseline |
|---|---|---|---|
| Q1 | `core_q1_gap.sql` | `serving_q1_gap.sql` | Median closest approach: 13.07 LD hazardous (n=1,027), 40.22 LD non-hazardous (n=3,127). |
| Q2 | `asteroid_orbit_profile.sql` | `serving_q2_gap_by_class.sql` | Hazardous vs non-hazardous medians (LD): Apollo 12.99/27.61; Aten 9.79/22.10; Amor 19.19/61.57; Atira 12.75/53.55 (2/4 asteroids). |
| Q3 | `asteroid_orbit_profile.sql` | `serving_q3_orbit_size.sql` | Mean approaches per asteroid decrease from 76.4 in the smallest orbit-size tenth to 7.8 in the largest. |
| Q4 | M4 notebook, §5 | `serving_q4_decades.sql` | About 3,300–3,600 past approaches per complete decade; 5,885 in the 2000s. The 1890s and 2200s are incomplete. |
| Q5 | `asteroid_orbit_profile.sql` | `serving_q5_training.sql` | 3,472 eligible asteroids on the 2026-10-17 baseline. |

The core and serving Q1 queries return the same two rows on the same baseline: `(0, 3127, 40.22)` and `(1, 1027, 13.07)`. The serving query reads the pre-aggregated asteroid table rather than repeating the core join and approach-level aggregation.

---

## 2. The design

```mermaid
erDiagram
    asteroid_clean ||--|| serving_asteroid : resolved_asteroid
    orbit_clean ||--o| serving_asteroid : orbit_attributes
    approach_clean ||--o{ serving_asteroid : approaches_collapsed
    approach_clean ||--o{ serving_earth_decade : decade_label_timing
```

| Serving table | Grain | Source | Rows: baseline → 2026-12-12 |
|---|---|---|---:|
| `serving_asteroid` | One row per resolved asteroid (`identity_flag = 'ok'`). | `asteroid_clean`, `orbit_clean`, `approach_clean`, plus name/ID from `asteroids`. | 5,030 → 5,209 |
| `serving_earth_decade` | One row per UTC decade, hazard label and timing (`past`/`predicted`). | `approach_clean` joined to `asteroid_clean`. | 65 → 65 |

### Measures and additivity

| Table / columns | Classification and aggregation |
|---|---|
| `serving_asteroid`: `n_earth`, `n_earth_past`, `n_earth_predicted`, `n_earth_unusual`, `n_earth_velocity`, `sum_earth_velocity_km_s` | Additive. Mean velocity is `SUM(sum_earth_velocity_km_s) / SUM(n_earth_velocity)`. |
| `serving_asteroid`: `closest_earth_km`, `closest_earth_ok_km`, `closest_earth_past_km` | Non-additive minima; re-aggregate with `MIN`. |
| `serving_asteroid`: `farthest_earth_km` | Non-additive maximum; re-aggregate with `MAX`. |
| `serving_asteroid`: orbital values, H, MOID and binary flags | Non-additive attributes/indicators; never sum continuous attributes. Binary indicators may be summed only when counting entities. |
| `serving_earth_decade`: `n_approaches`, `n_unusual`, `n_velocity`, `sum_miss_km`, `sum_velocity_km_s` | Additive. Recompute means from the relevant sum and count, not from averages of averages. |
| `serving_earth_decade`: `min_miss_km` | Non-additive minimum; re-aggregate with `MIN`. |

### Rules and build

| Rule | Applied once in `build_serving.py` |
|---|---|
| Identity | Include only `asteroid_clean.identity_flag = 'ok'`; the three reviewed duplicate IDs resolve to their numbered IDs. |
| Quality | Include Earth approaches with non-NULL cleaned miss distance (`ok` + `unusual_*`); retain the strict `ok` minimum separately. |
| Clock | UTC. `past`/`predicted` comes from `clean.py`'s `timing_flag` using the runner's `--run-time`. |
| Coverage | Store `is_covered` (≥3 approaches), `listing_limit_au`, `approach_coverage`, `has_orbit` and `is_complete_decade` as columns, not row filters. |
| Label | Carry the cleaned NASA hazard label and `hazardous_flag`; H and MOID remain label inputs and are excluded from M7 features. |
| Constants | `MIN_EARTH_APPROACHES=3`; `LISTING_CUTOFF_AU=0.2005`; full decades 1900–2190. |

`run_pipeline.py` runs `build_serving.py` after cleaning and before validation. It reads cleaned core tables, rebuilds both serving tables in one transaction, reconciles their counts and approach totals, and rolls back on failure. The build completed in 0.80 seconds on 2026-12-12. The `--run-time` value is passed by the runner; the build makes no independent time decision. SQL values are bound parameters, not formatted into SQL.

**No star schema.** Each question reads one serving table: Q1–Q3/Q5 use `serving_asteroid`; Q4 uses `serving_earth_decade`. A fact table at approach grain would force repeated aggregation back to asteroid grain. A date dimension is unnecessary because the only time grouping is UTC decade. A star schema should be reconsidered if future questions analyse individual approaches by several asteroid attributes, require finer calendar attributes, or need Type 2 history.

---

## 3. History: Type 1 or Type 2

### Decision

The serving layer answers current-state questions. None of Q1–Q5 asks what an asteroid's name, label or orbital solution was at an earlier retrieval. Descriptive attributes therefore use **Type 1**: the latest cleaned value is used and the serving tables are rebuilt on each run. Raw JSON snapshots preserve the retrieved source responses, but they are not Type 2 serving versions. A future “as known on retrieval date” question would require a Type 2 history table built from archived snapshots.

### Attribute decisions

| Serving object | Descriptive attribute | Decision | Reason |
|---|---|---|---|
| `serving_asteroid` | `name` | Type 1 | Latest NASA name is used; no query compares historical names. |
| `serving_asteroid` | `hazardous`, `hazardous_flag` | Type 1 | Current label and its current quality status are used for Q1/Q2 and M7. |
| `serving_asteroid` | `is_sentry_object` | Type 1 | Current Sentry status is sufficient for the present questions. |
| `serving_asteroid` | `absolute_magnitude_h`, `moid_au` | Type 1 | Latest values are retained as label inputs; historical values are not queried and they are excluded from model features. |
| `serving_asteroid` | `has_orbit`, `orbit_class` | Type 1 | Current orbit presence/class is used by Q2/Q5; `has_orbit` is derived from the current cleaned orbit row. |
| `serving_asteroid` | `eccentricity`, `inclination_deg`, `semi_major_axis_au` | Type 1 | Use the latest orbital solution for current-state analysis. |
| `serving_asteroid` | `perihelion_au` | Type 1 (derived) | Recomputed from current semi-major axis and eccentricity. |
| `serving_asteroid` | `semi_major_axis_flag`, `inclination_flag` | Type 1 (derived) | Recomputed by current cleaning rules. |
| `serving_asteroid` | `is_covered`, `listing_limit_au`, `approach_coverage` | Type 1 (derived/current status) | Recomputed or carried from current cleaned coverage information; no historical coverage query is required. |
| `serving_earth_decade` | `decade`, `hazardous`, `timing` | Not Type 1/2 attributes | These columns define the aggregate grain; the table is rebuilt from current cleaned data. |
| `serving_earth_decade` | `is_complete_decade` | Type 1 (fixed derived rule) | Determined by the fixed NASA date window (1900–2200), not by a changing asteroid attribute. |

`asteroid_key` and `source_id` are identifiers, not descriptive attributes. Counts, sums, minima and maxima are measures recalculated from the current cleaned approach set; they are classified in Section 2 rather than as Type 1/2 attributes.

### Evidence from raw snapshots

The comparison uses complete Browse snapshots (all pages 0–249) and the same 5,000 asteroid IDs. It covers 2026-11-29 through 2026-12-07; it is not seven consecutive daily snapshots.

| Snapshot | Retrieval date | Records |
|---|---|---:|
| 1 | 2026-11-29 | 5,000 |
| 2 | 2026-11-30, first retrieval | 5,000 |
| 3 | 2026-11-30, second retrieval | 5,000 |
| 4 | 2026-12-03 | 5,000 |
| 5 | 2026-12-04 | 5,000 |
| 6 | 2026-12-07 | 5,000 |

All snapshots contain the same 5,000 IDs. Between 2026-11-29 and 2026-12-07, the comparison found: one asteroid name change; 280 asteroids changed in each of six orbital numeric fields (`eccentricity`, `inclination`, semi-major axis, perihelion, aphelion and orbital period); 13 MOID changes; and no observed changes in hazard/Sentry flags, H, diameter bounds, designation or orbit-class type. The orbital differences are small numerical revisions in the sample.

Example: asteroid ID `2419624` changed from `419624 (2010 SO16)` to `419624 Prithvi (2010 SO16)`; `name_limited` changed from `NULL` to `Prithvi`. The comparison is limited to the 5,000-record sample and the fields listed above; it does not establish that no other asteroid or attribute changed outside this scope.

Reproduce with `python src/compare_snapshots.py`. The script reads local raw JSON only and prints the complete snapshots, pairwise changed-field counts and examples. Type 1 is selected because the current serving questions need the latest state; the observed revisions are preserved in raw snapshots, not as serving versions.

### Identity resolution

The three records below represent provisional and numbered IDs for the same physical asteroids, not Type 2 versions. The identity map resolves each under the numbered ID so the object is counted once.

| Duplicate source ID | Resolved numbered ID | Evidence summary |
|---|---|---|
| `3430309` | `2614134` | Same provisional designation `(2008 TC4)`, matching H and same listed approach. |
| `3801936` | `2678976` | Same `(2018 EH4)` designation and approach; only small H/miss-distance differences. |
| `54051300` | `2679786` | Same `(2020 QG3)` designation, H and listed approach. |

`body_alias_map` is separate reference data, not asteroid history: it contains six standard body-name mappings, including `Merc`→`Mercury` and `Juptr`→`Jupiter`.

---

## 4. Physical design, measured

### Database size and rows

Measurements below come from the successful `--skip-ingest` pipeline run `3cd5ddf8` at `2026-12-12T10:55Z`. Serving build completed; validation reported 5 PASS, 1 WARN, 0 STOP. The warning was freshness: the newest raw retrieval was 116.7 hours old, above the 36-hour limit.

| Metric | Value |
|---|---:|
| `data/asteroids.db` | 47,976,448 bytes (45.754 MiB) |
| SQLite page size / count | 4,096 bytes / 11,713 |
| Freelist pages | 0 |

| Object | Type | Rows |
|---|---|---:|
| `approach_clean` | Table | 152,353 |
| `approaches` | Table | 152,353 |
| `asteroid_clean` | Table | 5,212 |
| `asteroids` | Table | 5,212 |
| `orbit_clean` | Table | 5,000 |
| `orbits` | Table | 5,000 |
| `asteroid_identity_map` | Table | 3 |
| `body_alias_map` | Table | 6 |
| `quarantine` | Table | 0 |
| `serving_asteroid` | Table | 5,209 |
| `serving_earth_decade` | Table | 65 |
| `v_approach_clean` | View | 152,353 returned rows |
| `v_asteroid_clean` | View | 5,212 returned rows |

### Growth and 100× estimate

Growth is calculated from successful `src/clean.py` summaries in `pipeline_log.db`, using `approach_clean` rows.

| Observation | UTC | Rows |
|---|---|---:|
| First usable clean summary | 2026-11-30 08:31 | 151,842 |
| Latest clean summary | 2026-12-12 10:55 | 152,353 |
| Net increase / elapsed time | 12.1 days | +511 |
| Average observed net growth | | **42.23 rows/day** |

The largest table's 100× target is 15,235,300 rows (15,082,947 additional rows). At 42.23 net rows/day, the linear projection is about 357,150 days or **978 years**. This is an arithmetic extrapolation from a short, uneven observation period, not a forecast; the log includes runs with zero new rows. A 100× file-size extrapolation is about 4.47 GiB, but that size has not been benchmarked.

### Q1–Q5 plans and timings

`measure.py` opens the database read-only, enables `query_only`, performs one warm-up and reports five complete-fetch timings. Times are machine-dependent; plans and row counts describe the current database.

| Query | Rows | Five runs (ms) | Median (ms) |
|---|---:|---|---:|
| Q1 | 2 | 24.391, 22.450, 18.376, 14.218, 14.667 | **18.376** |
| Q2 | 8 | 55.155, 48.075, 43.303, 35.774, 28.582 | **43.303** |
| Q3 | 10 | 14.100, 15.606, 15.927, 22.777, 19.183 | **15.927** |
| Q4 | 33 | 0.663, 0.574, 0.565, 0.609, 0.567 | **0.574** |
| Q5 | 3,473 | 16.348, 11.591, 17.169, 15.296, 10.650 | **15.296** |

**Execution plans (SQLite `EXPLAIN QUERY PLAN`):**

```text
Q1
2|0|0 CO-ROUTINE ranked
5|2|0 CO-ROUTINE (subquery-3)
8|5|0 CO-ROUTINE (subquery-4)
11|8|216 SCAN serving_asteroid
25|8|0 USE TEMP B-TREE FOR ORDER BY
42|5|214 SCAN (subquery-4)
98|5|0 USE TEMP B-TREE FOR ORDER BY
116|2|214 SCAN (subquery-3)
170|0|214 SCAN ranked
182|0|0 USE TEMP B-TREE FOR GROUP BY
224|0|0 USE TEMP B-TREE FOR ORDER BY

Q2
2|0|0 CO-ROUTINE ranked
5|2|0 CO-ROUTINE (subquery-4)
8|5|0 CO-ROUTINE (subquery-5)
11|8|216 SCAN serving_asteroid
30|8|0 USE TEMP B-TREE FOR ORDER BY
50|5|206 SCAN (subquery-5)
112|5|0 USE TEMP B-TREE FOR ORDER BY
133|2|206 SCAN (subquery-4)
192|0|206 SCAN r
204|0|0 USE TEMP B-TREE FOR GROUP BY
243|0|0 CORRELATED SCALAR SUBQUERY 2
248|243|216 SCAN s
273|0|0 USE TEMP B-TREE FOR ORDER BY

Q3
2|0|0 CO-ROUTINE binned
5|2|0 CO-ROUTINE (subquery-3)
8|5|216 SCAN serving_asteroid
25|5|0 USE TEMP B-TREE FOR ORDER BY
41|2|206 SCAN (subquery-3)
88|0|206 SCAN binned
91|0|0 USE TEMP B-TREE FOR GROUP BY

Q4
8|0|225 SCAN serving_earth_decade USING INDEX sqlite_autoindex_serving_earth_decade_1
11|0|0 USE TEMP B-TREE FOR GROUP BY

Q5
2|0|216 SCAN serving_asteroid
```

`SCAN` is appropriate for these small serving tables; Q1–Q3 also sort/group with temporary B-trees. Q2 is slowest (43.303 ms median) and performs a second scan in its correlated subquery. No secondary index is justified by current timings (all below 44 ms). Reconsider Q2 first as data grows; test any candidate on a database copy and record plan, latency, build time and file size. For rebuilt tables, create future indexes after the insert, inside the transaction.

### Storage and serving-object choices

SQLite is appropriate for the current local batch workflow: the file is 45.754 MiB, the largest table has 152,353 rows, the serving build took 0.80 seconds, and all five query medians are below 44 ms. There is no demonstrated need for concurrent multi-writer access or a separate database service. At 100×, benchmark build time, Q2 latency, storage and concurrency before considering PostgreSQL or a columnar store; size alone is not a reason to migrate.

| Serving object | Choice | Reason |
|---|---|---|
| `serving_asteroid` | Physical table, rebuilt by pipeline | Stores identity resolution, per-asteroid approach aggregates and coverage once; reconciled before queries read it. |
| `serving_earth_decade` | Physical table, rebuilt by pipeline | Stores decade/label/timing aggregates and additive components once; Q4 reads 65 prepared rows. |

### `measure.py` output summary (2026-12-12T10:55Z)

```text
Database: data/asteroids.db
File size: 47,976,448 bytes (45.754 MiB)
Page count: 11,713 | Page size: 4,096 | Freelist: 0
Tables: 11 | Views: 2
serving_asteroid: 5,209 rows | no secondary indexes
serving_earth_decade: 65 rows | composite primary-key autoindex
Q1: 2 rows | median 18.376 ms
Q2: 8 rows | median 43.303 ms
Q3: 10 rows | median 15.927 ms
Q4: 33 rows | median 0.574 ms
Q5: 3,473 rows | median 15.296 ms
Connection: READ ONLY | Warm-up: 1 | Measured runs/query: 5
```

---

## 5. Validation

> **Kişi 3.** Document serving reconciliation, exactly-once and source-row checks, additive-part checks, coverage warning and each STOP failure drill. The build already performs transactional reconciliation before commit.

## 6. What this design does not handle

> **Everyone.** List questions that this design cannot answer efficiently and the first design change required.
