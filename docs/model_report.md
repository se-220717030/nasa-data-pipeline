# Model Report — NASA Near-Earth Asteroid Hazard Label

**Milestone:** M7  
**Team:** Burak Avşar · Rana Yalçın · Elif Şahin

| Section | Owner |
|---|---|
| 1–3 (problem, training table, leakage audit) | Burak Avşar (table), Elif Şahin (report) |
| 4–6, 8 (evaluation design, models, diagnosis, results) | Rana Yalçın (model), Elif Şahin (report) |
| 7, 9–11 (ceiling, uncertainty, model card, what would change the answer) | Elif Şahin |

> **Status (2026-12-21):** Model training and evaluation completed in pipeline run `637498ae`. The model card was generated at `models/asteroid_hazard_classifier.json`. The evaluation uses the 2026-12-07 source snapshot. The latest validation reported a 335-hour data freshness warning. The held-out test partition had also been inspected during earlier candidate-model experiments, which is disclosed in this report.

---

## 1. Problem Card

| | |
|---|---|
| **Question** | From an asteroid's orbit shape and its listed Earth approaches, can we tell whether NASA labels it *potentially hazardous*, without the two numbers that define the label? |
| **Target** | `hazardous` (NASA's `is_potentially_hazardous_asteroid`, cleaned in M3), 1 = potentially hazardous |
| **Unit** | One resolved asteroid (a row of `training_asteroid`; duplicate NASA IDs counted once, M3 I-08) |
| **Prediction time** | The pipeline's run time (`--run-time`; `build_training.py`). Every feature is intended to be available at that moment: the orbit and label as retrieved by then, and only Earth approaches that had happened by that date, not NASA's predicted future passes. Each row stores its prediction time and feature provenance, and `validate.py` checks it. |
| **Population** | Asteroids with a label, an orbit row and at least 3 listed Earth approaches (M4 coverage rule): **3,473** |
| **Base rate** | **977 hazardous of 3,473 = 28.1%** |
| **Who would use it, for what** | A triage score indicating which newly listed asteroids resemble those labelled hazardous before their size and MOID are well measured. It is not a replacement for NASA's label. |

**Why the label inputs are excluded.** NASA's rule is: hazardous if absolute magnitude H ≤ 22.0 (diameter about 140 m or more) and MOID ≤ 0.05 AU. With H and MOID as features, a model would learn the rule rather than infer risk from orbit information. The rule alone obtains F1 0.993 (section 7). Therefore, H, MOID and estimated diameter (computed from H) are excluded from the model features.

---

## 2. Training Table

**Table:** `training_asteroid` in `data/asteroids.db`, built by `src/build_training.py`. The model reads it through `sql/queries/training_q1_model_input.sql`.

**Grain:** One row per resolved asteroid that can be modelled: it has a hazard label, a known orbit, and at least 3 listed Earth approaches (`serving_asteroid.is_covered = 1`, the M4/M6 rule). Duplicate NASA IDs are counted once. `asteroid_key` is the primary key and `source_id` is unique. One row per asteroid is also the independent unit of the uncertainty analysis (section 9): the bootstrap resamples asteroids, never approaches.

**Final training population:** 3,473 asteroids, including 977 hazardous asteroids (28.1%) and 2,496 non-hazardous asteroids (71.9%).

**Pipeline run:** `637498ae`, with run time `2026-12-21T13:11Z`.

**Additional population detail:** The 2026-12-07 raw data contains 3,473 asteroids and 977 hazardous asteroids (28.1%). By orbit class: APO 1,996 (813 hazardous), AMO 1,091 (56), ATE 381 (106), IEO 5 (2). Burak's first build on the 2026-10-17 raw data had 3,472 rows and 978 hazardous; every section of this report uses the 2026-12-07 data.

**Where it sits in the pipeline:**

`ingest → load → clean → build_serving → build_training → validate → train_model`

`build_training` is a separate pipeline step. It creates the training table and performs reconciliation checks. The training table is validated before model training begins. It is logged in `pipeline_run` with its SUMMARY line.

**Prediction time:** The pipeline's run time (`--run-time`), using the same clock across pipeline steps. This is the moment at which the NASA record has been retrieved and a triage score would be computed. Every row stores this value in `prediction_time`.

**Target:** `hazardous` (NASA's `is_potentially_hazardous_asteroid`, 0/1) from `serving_asteroid`, with `hazardous_flag` (`ok` / `label_rule_mismatch`) and `label_retrieved_at`. In the 2026-12-07 data, 13 rows are `label_rule_mismatch`: NASA's label disagrees with its own H/MOID rule. These mismatches explain why even the perfect H/MOID rule has recall below 1.0.

### Features: source and time of each

| Feature | Source table | Known at (stored in the row) |
|---|---|---|
| `orbit_class` | `serving_asteroid` ← `orbit_clean` ← `orbits` | `orbit_determined_at` (`orbits.orbit_determination_date`), retrieved `orbit_retrieved_at` |
| `eccentricity` | Same | Same |
| `inclination_deg` | Same | Same |
| `semi_major_axis_au` | Same | Same |
| `perihelion_au` = a(1 − e) | Same | Same |
| `n_earth_past` | `approach_clean`, Earth approaches, quality `ok` + `unusual_*`, `timing_flag = 'past'` | Approaches dated on or before `approaches_until` = date(`prediction_time`); newest one used: `last_approach_at` |
| `mean_earth_velocity_past_km_s` | Same past approaches | Same; NULL for 34 asteroids with no past approach, imputed by the model pipeline |

Approaches use day granularity, following the M5 timing rule. An approach on the run day counts as past, even if it occurred later that day. This can create a small same-day timing limitation, discussed in section 3. In run `e7f30a07`, no asteroid has an approach on the run day; the newest is `2026-12-20T14:04Z`.

The table contains the features that passed the leakage audit. The model uses six numeric features and one categorical feature, as listed in section 5.

### Removed for leakage

The following fields are excluded:

- `absolute_magnitude_h`, `moid_au`, and diameter: these define or directly encode the target rule.
- `closest_earth_km`, `closest_earth_ok_km`, `closest_earth_past_km`, and `farthest_earth_km`: these are related to MOID and can act as proxies for the target definition.
- `listing_limit_au`: NASA's undocumented 0.2 / 0.5 AU listing cut-off may be related to MOID or size.
- `is_sentry_object`: NASA's impact-monitoring list is a downstream assessment, not an independent orbit property.
- `n_earth` and `n_earth_predicted`: these include NASA's predicted future approaches, which are not historical information available at prediction time.

### Transaction and reproducibility

The training table is built transactionally. The process drops and recreates `training_asteroid`, inserts the selected rows, and performs reconciliation checks within a transaction. If a check fails, the transaction rolls back and the previous table remains available.

The transaction uses `DROP TABLE IF EXISTS training_asteroid`, `CREATE TABLE ... STRICT`, `INSERT ... SELECT`, and two reconciliation checks: rows equal modellable serving rows, and hazardous rows equal modellable hazardous serving rows. These operations run between one `BEGIN` and one `COMMIT`. Any error rolls back and exits with code 1.

The rollback behaviour was tested by forcing a reconciliation failure. The process exited with code 1 and reported `STATUS: FAILED (rolled back)`, while the previous table retained its rows.

The run time is passed as a named SQL parameter rather than formatted into the SQL string. Rebuilding with the same run time and raw data is expected to produce the same table.

### STOP checks

`src/validate.py` runs after `build_training` and before `train_model`.

| STOP check | Fails when |
|---|---|
| Training target valid | A row is not a valid unit, its target differs from the serving label, a valid unit is missing, or only one class is present |
| Training feature time | There are multiple prediction times, a time is after the run time, label or orbit data were retrieved after prediction time, an orbit was determined after prediction time, or a future approach was used |
| Training one row per asteroid | An `asteroid_key` or `source_id` appears more than once |
| Training table present | `training_asteroid` is missing |

`python src/validate.py --self-test` tests the validation checks using a copy of the database. The reported self-test result was **12/12 passed**. The 12 tests include the earlier checks and three additional cases: a flipped target, an orbit determined after prediction time, and a duplicated asteroid.

### STOP drill

The `PIPELINE_DRILL=training_future_approaches` drill makes `build_training` count all listed Earth approaches, including NASA's future predictions, as historical approaches. The build can complete, but `validate.py` must detect the incorrect feature values and stop the pipeline.

The recorded drill produced a STOP result: 3,330 approach features used an approach after `approaches_until`, and 3,330 `n_earth_past` values did not match the serving layer's historical counts. The validation script exited with code 1, and `train_model.py` did not run.

Repeated on 2026-12-21 on the 2026-12-07 data (`--skip-ingest`): the same STOP with the same 3,330 rows. The result was `SUMMARY pass=13 warn=1 stop=1 info=2 status=STOP`. The warning concerned data freshness because no new download occurred and the raw files were 335 hours old. The pipeline failed at `src/validate.py` with exit code 1 in run `9ef41c5d`. The normal run immediately afterwards, `e7f30a07`, completed successfully.

---

## 3. Leakage Audit

A feature leaks if it is not known at prediction time or if it carries the target's own definition. The audit covers the 3,473 modelled asteroids.

| Candidate | Source | Known at prediction time? | Relation to the label | Verdict |
|---|---|---|---|---|
| `absolute_magnitude_h` | `asteroid_clean` | Yes | Defines the label (H ≤ 22) | Excluded |
| `moid_au` | `orbit_clean` | Yes | Defines the label (MOID ≤ 0.05 AU): 66.5% hazardous at ≤ 0.05 AU, 0.0% above | Excluded |
| Estimated diameter | Raw data | Yes | Computed from H | Excluded |
| `closest_earth_km` | Approaches | Yes | Bounded by MOID and acts as a MOID proxy; 60.5% hazardous when ≤ 0.05 AU, 10.1% above | Excluded |
| `closest_earth_ok_km`, `closest_earth_past_km`, `farthest_earth_km` | Approaches | Yes | Related to MOID | Excluded |
| `listing_limit_au` | Derived from the farthest listed pass | Yes | NASA's undocumented listing cut-off may follow MOID or size; 39.7% hazardous on the 0.2 AU list, 18.8% on the 0.5 AU list | Excluded |
| `is_sentry_object` | `asteroids` | Yes | Downstream NASA impact-monitoring assessment; all 35 Sentry asteroids in the population are non-hazardous | Excluded |
| `n_earth`, `n_earth_predicted` | Approaches | No | Include predicted future passes | Excluded |
| `n_earth_past` | Past approaches only | Yes, by construction | May carry some MOID-related signal through historical listing behaviour | Included |
| `eccentricity`, `inclination_deg`, `semi_major_axis_au`, `perihelion_au`, `orbit_class` | `orbit_clean` | Yes | Describe orbit shape; do not independently reconstruct MOID without additional orbit angles | Included |
| `mean_earth_velocity_past_km_s` | Past approaches only | Yes, by construction | Describes historical approach velocity | Included |

### Where statistics are fitted

The final pipeline run (`637498ae`, 2026-12-21) uses the following training-only fitting procedure.

| Statistic | Fitted on | How it is kept off the test set |
|---|---|---|
| Train/test split | — | Created first using `train_test_split`, 20% test, stratified on the label, random seed 42 |
| Median imputation, missing indicators and standard scaling | Training folds | Inside the scikit-learn Pipeline; refitted within each cross-validation fold |
| Most-frequent imputation and one-hot encoding of `orbit_class` | Training folds | Inside the same Pipeline; unknown categories are ignored |
| Regularisation `alpha` and `class_weight` | Training partition | 5-fold stratified `GridSearchCV`, scored by average precision |
| Decision threshold | Training partition | Selected from training-only out-of-fold predictions using balanced accuracy; selected threshold = 0.2143957 |
| Baselines | Training partition | Fitted on training rows and evaluated on the held-out partition |

No preprocessing statistic or model setting was fitted using test labels. However, the test partition was inspected during earlier candidate-model experiments. Therefore, it is not an untouched final test set, and its results should be interpreted as a limited held-out evaluation rather than an independent final estimate.

The hyperparameters and threshold are selected using training data. The same training data are used for model development, so cross-validation and threshold-selection results may be somewhat optimistic. The held-out evaluation provides an additional comparison, but the earlier inspection of this partition limits its independence.

### Known minor timing limitation: same-day approaches

Approaches are dated by day, following the M5 timing rule. An approach on the run day counts as past even if it occurs later that day. Therefore, a same-day approach can be included even when it occurs after the exact pipeline run time. This can increase `n_earth_past` by at most one and slightly shift mean historical velocity for affected asteroids. The approach data do not provide a sufficiently precise time boundary to remove this limitation.

---

## 4. Baselines and Evaluation Design

Three baselines were used to assess whether the full feature set adds predictive value:

1. **Majority class:** Always predicts non-hazardous. This establishes the accuracy and PR-AUC of a constant classifier.
2. **Stratified dummy:** Predicts classes according to the training class distribution. This provides a simple reference that accounts for class imbalance.
3. **Orbit-class-only model:** An L2-regularized Logistic Regression using only `orbit_class`. This tests whether the remaining numerical orbit and historical-approach features add information beyond orbit class.

### Split

The dataset contains 3,473 resolved asteroids, with one row per asteroid. A stratified 80/20 train/test split was created using random seed 42. This produces 2,778 training rows and 695 test rows. Since each asteroid appears only once, the test partition holds out entire asteroid entities rather than additional observations of entities already in training.

The split is from a single data snapshot, not a future-time or rolling-origin evaluation. The test partition was also inspected during earlier candidate-model experiments. Therefore, although the final script reports the selected model's test metrics, this partition cannot be described as a completely untouched final test set. This limits the strength of the generalization claim.

### Development and tuning

Model settings were selected using 5-fold stratified cross-validation on the training partition only. Average precision (PR-AUC) was the primary selection metric. The classification threshold was selected separately using training-only out-of-fold predictions.

### Metrics

With a positive-class rate of 28.1%, accuracy alone is misleading: the majority-class baseline achieves 71.8% accuracy while detecting no hazardous asteroids.

PR-AUC is the primary metric because it evaluates precision-recall performance for the positive class. Precision, recall and F1 are also reported to show the trade-off at the selected threshold. The no-skill PR-AUC reference is approximately 0.281.

---

## 5. Models and Tuning

The selected model is an L2-regularized Logistic Regression implemented inside a scikit-learn Pipeline.

### Input features

- Numeric: `eccentricity`, `inclination_deg`, `semi_major_axis_au`, `perihelion_au`, `n_earth_past`, `mean_earth_velocity_past_km_s`.
- Categorical: `orbit_class`.

### Preprocessing pipeline

- Numeric missing values are imputed with the median.
- Missing-value indicators are added for numeric features.
- Numeric features are standardized using `StandardScaler`.
- Missing categorical values are imputed using the most frequent value.
- `orbit_class` is one-hot encoded with unknown categories ignored.

All preprocessing steps are inside the Pipeline. Their statistics are fitted within the training folds during cross-validation and on the training partition for the final model. No preprocessing statistic is fitted on test rows.

### Hyperparameter selection

A 5-fold stratified `GridSearchCV` searched the following settings:

- `classifier__alpha`: 0.01, 0.1, 1, 10, 33.333333
- `classifier__class_weight`: `None`, `balanced`

Average precision (PR-AUC) was used to select the settings. The selected configuration was:

- `alpha = 0.1`
- `class_weight = None`
- Best cross-validation PR-AUC = **0.4789**

The decision threshold was selected using balanced accuracy on training-only out-of-fold predictions. The resulting threshold was **0.2143957**. It was not selected using test labels.

The orbit-class-only baseline uses the same general Logistic Regression approach but receives only `orbit_class`. The majority-class and stratified baselines are implemented with `DummyClassifier`.

No rolling-origin evaluation was performed. The cross-validation and threshold-selection procedures use training data only.

---

## 6. Diagnosis

The full model achieved a training PR-AUC of 0.479 and a test PR-AUC of 0.422. The decrease of approximately 0.058 indicates that performance is lower on held-out entities than on the training data. This is consistent with some generalization gap, although the test set's previous use in model experiments limits how confidently this gap can be interpreted.

At the selected threshold of 0.2144, training recall was 0.924 and test recall was 0.949. Test precision was 0.383, meaning that many asteroids flagged by the model were not hazardous according to the target label.

### Test confusion matrix

| | Predicted non-hazardous | Predicted hazardous |
|---|---:|---:|
| Actual non-hazardous | 199 | 300 |
| Actual hazardous | 10 | 186 |

The model detected 186 of 196 hazardous asteroids in the test partition, but also produced 300 false positives. This reflects the low decision threshold and the emphasis on recall.

The orbit-class-only baseline achieved a test PR-AUC of 0.389, compared with 0.422 for the full model. This suggests that the numerical orbit and historical-approach features add some predictive information beyond orbit class alone.

The available results do not establish that the model is severely overfitting. They show a moderate reduction in PR-AUC from training to test, high recall, and a substantial false-positive count. Further diagnosis by orbit class and additional independent or temporal validation would be needed to identify the main source of errors.

---

## 7. Ceiling

How good can any model be with these features? The label is a fixed rule on two numbers the model may not use, so the best possible scores without them can be measured directly. Each line is a perfect rule that knows only what is in its name, on the 3,473 asteroids.

| A perfect rule that knows | Precision | Recall | F1 | Errors |
|---|---:|---:|---:|---|
| H and MOID (NASA's rule) | 1.000 | 0.987 | **0.993** | 13 hazardous that break the rule (`label_rule_mismatch`, M3) |
| MOID only | 0.665 | 1.000 | **0.799** | 492 asteroids that pass close but are small (H > 22) |
| H only | 0.342 | 0.987 | 0.508 | 1,853 large asteroids whose orbit never comes within 0.05 AU |
| Nothing (constant at the base rate) | — | — | PR-AUC 0.281 | — |

### What this means for M7

Our features describe the orbit's shape, not its size, so they can at best stand in for MOID. Even a perfect stand-in would stop near F1 0.80, because many close-passing asteroids are non-hazardous only because they are small.

A model that comes close to 0.80 has learned most of what orbit shape can say. A model that goes clearly above it may indicate leakage through a size or MOID proxy and must be investigated.

### Rare event or not

The task brief treats hazard as a rare event. Here it is not extremely rare: 28.1% of the population, with 977 independent positive asteroids (each asteroid is one row). The positive count is large enough to support a meaningful precision-recall analysis. The uncertainty analysis in section 9 resamples asteroids, not approaches.

---

## 8. Results

The following results come from pipeline run `637498ae`, using 3,473 rows from the training table. The primary evaluation metric is PR-AUC (average precision). Precision, recall and F1 are also included to show classification performance at the selected threshold.

| Model | Test PR-AUC | Precision | Recall | F1 |
|---|---:|---:|---:|---:|
| Majority-class baseline | 0.2820 | 0.0000 | 0.0000 | 0.0000 |
| Stratified baseline | 0.2880 | 0.3021 | 0.2959 | 0.2990 |
| Orbit-class-only baseline | 0.3888 | 0.3956 | 0.8316 | 0.5362 |
| Full L2 Logistic Regression | **0.4215** | 0.3827 | **0.9490** | 0.5455 |

The full model achieved the highest PR-AUC among the evaluated baselines and the selected model. Its PR-AUC was approximately 0.033 higher than the orbit-class-only baseline. The full model also achieved higher recall, while its precision was slightly lower.

The selected threshold was 0.2143957. On the test partition, the model correctly identified 186 of 196 hazardous asteroids, while producing 300 false positives.

The test results should be interpreted with the evaluation limitation described in section 4: the same held-out partition was inspected in earlier candidate-model experiments. They are therefore not evidence from a completely untouched final test.

### Full model test metrics

| Metric | Value |
|---|---:|
| Accuracy | 0.5540 |
| Balanced accuracy | 0.6739 |
| Precision | 0.3827 |
| Recall | 0.9490 |
| F1 | 0.5455 |
| ROC-AUC | 0.7146 |
| PR-AUC | 0.4215 |
| Threshold | 0.2144 |

The confusion matrix is shown in section 6.

---

## 9. Uncertainty

A paired bootstrap with 2,000 resamples was performed to compare the full L2 Logistic Regression model against the orbit-class-only baseline. The resampling unit was `asteroid_key`, because the training table contains one row per resolved asteroid and each asteroid is an independent prediction unit in this evaluation.

The bootstrap calculates both models' scores on the same resampled asteroids and then calculates the difference (full model minus baseline).

| Metric | Difference | 95% interval |
|---|---:|---:|
| PR-AUC | +0.0327 | [0.0004, 0.0843] |
| F1 | +0.0093 | [-0.0151, 0.0342] |
| Precision | -0.0129 | [-0.0311, 0.0050] |
| Recall | +0.1173 | [0.0734, 0.1659] |

The PR-AUC difference is positive, but its lower confidence bound is close to zero. The F1 and precision intervals include zero, so the bootstrap does not establish a clear improvement in those metrics. The recall interval is entirely positive, indicating a more consistent recall improvement over the orbit-class-only baseline.

These intervals describe uncertainty conditional on this particular held-out snapshot split. They do not establish performance on a future-time sample or on the entire near-Earth asteroid population. The previous inspection of the test partition also limits the strength of the comparison.

---

## 10. Model Card

The pipeline generated the model card at `models/asteroid_hazard_classifier.json`.

### Key fields

- **Model file:** `models/asteroid_hazard_classifier.joblib`
- **Model card:** `models/asteroid_hazard_classifier.json`
- **Built from run:** `637498ae`
- **Target:** `hazardous`
- **Unit:** One resolved asteroid
- **Prediction time:** `2026-12-21T13:11Z`
- **Training rows:** 2,778
- **Test rows:** 695
- **Features:** Six numeric features and one categorical feature (`orbit_class`)
- **Model:** L2-regularized Logistic Regression
- **Selected settings:** `alpha = 0.1`, `class_weight = None`
- **Settings selection:** 5-fold stratified cross-validation using average precision on training rows
- **Threshold:** 0.2143957, selected using training-only out-of-fold predictions and balanced accuracy
- **Primary test metric:** PR-AUC = 0.4215
- **Paired uncertainty:** 2,000-resample bootstrap comparing the full model with the orbit-class-only baseline

The JSON model card contains the complete feature list, fitted preprocessing details, baseline metrics, training and test metrics, bootstrap intervals and known limitations. It is generated by `train_model.py` and should be treated as the source of truth for reported model results.

### Pipeline validation

The latest pipeline validation completed with:

- 14 PASS
- 1 WARN
- 0 STOP
- 2 INFO

The warning concerns data freshness: the newest retrieved source record was approximately 335 hours older than the pipeline run, exceeding the 36-hour freshness limit. The model was trained successfully, but its input data should not be described as freshly retrieved.

---

## 11. What Would Change the Answer

- **A size measurement that is not H.** The ceiling in section 7 is set by size. Any feature carrying size information, such as albedo or radar-derived diameter, could raise the ceiling. Such a feature would require the same leakage audit as H.
- **The two missing orbit angles.** With the longitude of the ascending node and the argument of perihelion, MOID can be computed from the orbit. Adding these fields would allow the model to reconstruct part of the label rule. This is a leakage decision, not simply a feature improvement.
- **A different population.** The 3,473 asteroids are NASA's first 250 browse pages plus covered feed asteroids, not all near-Earth asteroids. Small, faint asteroids may be under-represented, which could change the base rate and precision on a full catalogue.
- **The coverage rule.** Only asteroids with at least 3 listed Earth approaches are modelled. Lowering this requirement would add asteroids with an orbit but only 1 or 2 listed passes. These asteroids may provide less information for the historical-approach features.
- **Label revisions.** NASA may revise an orbit or H value, which can change the target label. Predictions based on older catalogue versions may therefore become outdated.
- **The 13 rule mismatches.** NASA's label disagrees with its own H/MOID rule for 13 asteroids. These mismatches limit the recall of a perfect rule and deserve further investigation.

### When not to trust the model

The following limitations apply to the model produced by pipeline run `637498ae`.

- **When H and MOID are known.** NASA's rule answers the question directly (F1 0.993, section 7). This model is intended for triage when size and MOID are not yet well measured; it is not a replacement for the rule.
- **As an impact forecast.** "Potentially hazardous" is a screening label for close-passing, large asteroids. It does not represent the probability of an impact, and neither does the model.
- **As a statement about size.** The features do not directly include asteroid size. Close-passing small asteroids can therefore be flagged even though they are not hazardous according to the target label. A high model score must not be interpreted as evidence that an asteroid is large.
- **A single flag as a decision.** The threshold is selected for balanced accuracy on training-only out-of-fold predictions and is 0.2144. At this threshold, test recall is 0.949 and precision is 0.383. The model detects most hazardous asteroids but produces many false positives. Its output should be used as a triage signal, not a verdict.
- **Outside the training population.** Asteroids with fewer than 3 listed Earth approaches, without an orbit row (feed-only), or from an orbit class with very few examples are outside the model's reliable coverage. The Atira class (`IEO`) has only 5 asteroids, 2 of them hazardous.
- **On another catalogue.** The model was trained on a population with a 28.1% hazardous base rate. A different catalogue may have a different base rate and feature distribution. Its probabilities and threshold should not be assumed to transfer without validation and possible recalibration.
- **After the orbits are revised.** Orbit attributes can change when NASA publishes a new orbit solution. Predictions made before and after such revisions may not be directly comparable.
- **If a new feature lifts F1 clearly above about 0.80.** This exceeds the approximate ceiling suggested by the MOID-only rule in section 7. Such an improvement should trigger a leakage audit for size or MOID proxies before being accepted.