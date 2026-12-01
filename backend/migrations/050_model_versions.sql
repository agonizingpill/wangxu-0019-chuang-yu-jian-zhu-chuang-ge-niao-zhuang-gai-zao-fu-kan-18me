-- Model version registry, held-out blind tests, and blind-test evaluations.
-- A model version is either a candidate, the single active production version,
-- or a retired version replaced through an accepted blind-test evaluation.
CREATE TABLE model_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    label text NOT NULL UNIQUE CHECK (label ~ '^[A-Z0-9-]{3,32}$'),
    status text NOT NULL DEFAULT 'candidate'
        CHECK (status IN ('candidate', 'active', 'retired')),
    training_digest text NOT NULL CHECK (length(training_digest) = 64),
    training_count integer NOT NULL CHECK (training_count >= 48),
    params jsonb NOT NULL CHECK (jsonb_typeof(params) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    retired_at timestamptz
);
-- At most one production version may be active at any moment.
CREATE UNIQUE INDEX model_versions_one_active
    ON model_versions ((1)) WHERE status = 'active';

-- Blind-test observations are recorded separately and are never read by the
-- training cohort (see domain/references.py); they only feed evaluations.
CREATE TABLE blind_test_records (
    code text PRIMARY KEY CHECK (code ~ '^[A-Z0-9-]{3,32}$'),
    glazing text NOT NULL CHECK (glazing IN ('mirror', 'clear', 'tinted')),
    reflectance double precision NOT NULL CHECK (reflectance BETWEEN 0 AND 1),
    greenery_distance_m double precision NOT NULL CHECK (greenery_distance_m BETWEEN 0 AND 300),
    exposure_minutes integer NOT NULL CHECK (exposure_minutes BETWEEN 60 AND 3600),
    observed_incidents integer NOT NULL CHECK (observed_incidents BETWEEN 0 AND 500),
    recorded_at timestamptz NOT NULL DEFAULT now()
);

-- One evaluation row per candidate/baseline pair. A candidate may be evaluated
-- repeatedly against different baselines as production versions are replaced.
CREATE TABLE model_evaluations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    candidate_version_id bigint NOT NULL REFERENCES model_versions(id),
    baseline_version_id bigint NOT NULL REFERENCES model_versions(id),
    status text NOT NULL CHECK (status IN ('accepted', 'rejected')),
    decision_reason text NOT NULL CHECK (length(decision_reason) BETWEEN 8 AND 600),
    observed_count integer NOT NULL CHECK (observed_count >= 1),
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    trials jsonb NOT NULL CHECK (jsonb_typeof(trials) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (candidate_version_id <> baseline_version_id),
    UNIQUE (candidate_version_id, baseline_version_id)
);
CREATE INDEX model_evaluations_candidate_latest
    ON model_evaluations (candidate_version_id, id DESC);

-- Screenings are pinned to the model version in use when the job was accepted.
ALTER TABLE pane_screenings
    ADD COLUMN model_version_id bigint REFERENCES model_versions(id);
-- The NOT NULL constraint is added by bootstrap.provision_baseline once the
-- baseline version exists and any legacy screenings have been backfilled.
