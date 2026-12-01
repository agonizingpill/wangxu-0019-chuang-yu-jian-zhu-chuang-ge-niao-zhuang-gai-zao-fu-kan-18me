"""Model version registry, held-out blind tests, evaluation and promotion.

Training data (``reference_surveys``) and blind-test data
(``blind_test_records``) are stored in separate tables. Only the reference
cohort is ever fitted; blind tests exclusively back the head-to-head
evaluation between a candidate version and the version currently in
production. A candidate is promoted only when every glazing material is
represented and its per-material mean absolute error never rises.
"""
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.catalog import Glazing, Reference
from domain.references import cohort
from domain.risk_model import BASELINE_PARAMS, fit_model, predict

BASELINE_LABEL = "BASELINE-V1"
# Float tolerance for "MAE must not increase": equal or fractionally lower
# counts as keeping the bar, while any materialized regression is rejected.
MAE_EPSILON = 1e-9
# Advisory lock namespaces (application-defined bigint constants).
LOCK_EVALUATION = 912050
LOCK_ACTIVATION = 912051


class BlindTestInput(BaseModel):
    code: Reference
    glazing: Glazing
    reflectance: float = Field(ge=0, le=1)
    greenery_distance_m: float = Field(ge=0, le=300)
    exposure_minutes: int = Field(ge=60, le=3600)
    observed_incidents: int = Field(ge=0, le=500)


class CandidateParams(BaseModel):
    max_iter: int = Field(default=70, ge=20, le=200)
    max_leaf_nodes: int = Field(default=8, ge=3, le=31)
    min_samples_leaf: int = Field(default=6, ge=2, le=30)


class CandidateInput(BaseModel):
    label: Reference
    params: CandidateParams = Field(default_factory=CandidateParams)


# --------------------------------------------------------------------------- #
# Baseline provisioning
# --------------------------------------------------------------------------- #
def provision_baseline(conn):
    """Ensure a production model version exists and screenings are pinned to it.

    Runs inside the caller's transaction. On a fresh database it materializes
    BASELINE-V1 from the current reference cohort, backfills any legacy
    screenings, then makes the pin mandatory. Returns the active version or
    ``None`` when reference data is not sufficient to fit a model yet.
    """
    baseline = conn.execute(
        "SELECT * FROM model_versions WHERE label=%s", (BASELINE_LABEL,),
    ).fetchone()
    if baseline is None:
        records, digest = cohort(conn)
        baseline = conn.execute(
            "INSERT INTO model_versions (label,status,training_digest,training_count,params,activated_at) "
            "VALUES (%s,'active',%s,%s,%s,now()) RETURNING *",
            (BASELINE_LABEL, digest, len(records), Jsonb(BASELINE_PARAMS)),
        ).fetchone()
    conn.execute(
        "UPDATE pane_screenings SET model_version_id=%s WHERE model_version_id IS NULL",
        (baseline["id"],),
    )
    # Idempotent: a no-op once the column already rejects nulls.
    conn.execute("ALTER TABLE pane_screenings ALTER COLUMN model_version_id SET NOT NULL")
    return active_version(conn)


def active_version(conn, *, lock=False):
    row = conn.execute(
        "SELECT * FROM model_versions WHERE status='active'"
        + (" FOR UPDATE" if lock else "")
    ).fetchone()
    if row is None:
        raise DomainError(409, "No active model version is provisioned")
    return row


def version(conn, version_id):
    row = conn.execute("SELECT * FROM model_versions WHERE id=%s", (version_id,)).fetchone()
    if row is None:
        raise DomainError(404, "Model version not found")
    return row


def list_versions(conn):
    return conn.execute(
        "SELECT * FROM model_versions ORDER BY id"
    ).fetchall()


# --------------------------------------------------------------------------- #
# Blind-test records (never used for training)
# --------------------------------------------------------------------------- #
def register_blind(conn, body):
    return conn.execute(
        "INSERT INTO blind_test_records "
        "(code,glazing,reflectance,greenery_distance_m,exposure_minutes,observed_incidents) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
        (body.code, body.glazing.value, body.reflectance, body.greenery_distance_m,
         body.exposure_minutes, body.observed_incidents),
    ).fetchone()


def blind_records(conn):
    return conn.execute(
        "SELECT * FROM blind_test_records ORDER BY code"
    ).fetchall()


def blind_cohort(conn):
    rows = blind_records(conn)
    if not rows:
        raise DomainError(409, "No held-out blind-test records are available for evaluation")
    present = {row["glazing"] for row in rows}
    missing = [material.value for material in Glazing if material.value not in present]
    if missing:
        raise DomainError(
            409, "Blind-test records must cover every glazing material; missing: " + ", ".join(missing)
        )
    return rows


# --------------------------------------------------------------------------- #
# Candidate registration
# --------------------------------------------------------------------------- #
def register_candidate(conn, body):
    records, digest = cohort(conn)
    return conn.execute(
        "INSERT INTO model_versions (label,status,training_digest,training_count,params) "
        "VALUES (%s,'candidate',%s,%s,%s) RETURNING *",
        (body.label, digest, len(records), Jsonb(body.params.model_dump())),
    ).fetchone()


# --------------------------------------------------------------------------- #
# Blind-test evaluation against the currently active version
# --------------------------------------------------------------------------- #
def _evaluation_view(conn, row):
    candidate = version(conn, row["candidate_version_id"])
    baseline = version(conn, row["baseline_version_id"])
    return {
        **row,
        "candidate_label": candidate["label"],
        "baseline_label": baseline["label"],
    }


def evaluate(conn, candidate_id):
    candidate = version(conn, candidate_id)
    # Serialize repeated evaluations of the same candidate so retries return
    # the stored evaluation instead of racing on the unique pair constraint.
    conn.execute("SELECT pg_advisory_xact_lock(%s, %s)", (LOCK_EVALUATION, candidate_id))
    baseline = active_version(conn)
    if candidate["id"] == baseline["id"]:
        raise DomainError(409, "The active production version cannot be evaluated against itself")

    existing = conn.execute(
        "SELECT * FROM model_evaluations WHERE candidate_version_id=%s AND baseline_version_id=%s",
        (candidate["id"], baseline["id"]),
    ).fetchone()
    if existing is not None:
        return _evaluation_view(conn, existing)

    blind = blind_cohort(conn)
    evidence, _digest = cohort(conn)
    counts = [row["incidents"] for row in evidence]
    baseline_model = fit_model(evidence, counts, baseline["params"])
    candidate_model = fit_model(evidence, counts, candidate["params"])

    trials = []
    for record in blind:
        baseline_pred = predict(baseline_model, record, record["exposure_minutes"])
        candidate_pred = predict(candidate_model, record, record["exposure_minutes"])
        observed = record["observed_incidents"]
        trials.append({
            "code": record["code"],
            "glazing": record["glazing"],
            "exposure_minutes": record["exposure_minutes"],
            "observed_incidents": observed,
            "baseline_prediction": baseline_pred,
            "candidate_prediction": candidate_pred,
            "baseline_abs_error": abs(observed - baseline_pred),
            "candidate_abs_error": abs(observed - candidate_pred),
        })

    metrics = {}
    regressions = []
    for material in Glazing:
        material_trials = [trial for trial in trials if trial["glazing"] == material.value]
        baseline_mae = sum(t["baseline_abs_error"] for t in material_trials) / len(material_trials)
        candidate_mae = sum(t["candidate_abs_error"] for t in material_trials) / len(material_trials)
        delta = candidate_mae - baseline_mae
        metrics[material.value] = {
            "observed_count": len(material_trials),
            "baseline_mae": baseline_mae,
            "candidate_mae": candidate_mae,
            "mae_delta": delta,
        }
        if delta > MAE_EPSILON:
            regressions.append(
                f"{material.value} MAE {baseline_mae:.4f} -> {candidate_mae:.4f}"
            )

    accepted = not regressions
    if accepted:
        reason = (
            "Accepted: every glazing material is represented and candidate MAE "
            "does not exceed the active version on any material."
        )
    else:
        reason = "Rejected: MAE increased on " + "; ".join(regressions)

    row = conn.execute(
        "INSERT INTO model_evaluations "
        "(candidate_version_id,baseline_version_id,status,decision_reason,observed_count,metrics,trials) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (candidate["id"], baseline["id"], "accepted" if accepted else "rejected",
         reason, len(trials), Jsonb(metrics), Jsonb(trials)),
    ).fetchone()
    return _evaluation_view(conn, row)


def evaluation(conn, evaluation_id):
    row = conn.execute(
        "SELECT * FROM model_evaluations WHERE id=%s", (evaluation_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Model evaluation not found")
    return _evaluation_view(conn, row)


def latest_evaluation(conn, candidate_id):
    version(conn, candidate_id)
    row = conn.execute(
        "SELECT * FROM model_evaluations WHERE candidate_version_id=%s ORDER BY id DESC LIMIT 1",
        (candidate_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "No evaluation exists for this model version")
    return _evaluation_view(conn, row)


# --------------------------------------------------------------------------- #
# Activation (idempotent, serialized, baseline-guarded)
# --------------------------------------------------------------------------- #
def activate(conn, candidate_id):
    # Serialize all promotions so each candidate is compared with and swaps
    # against the single version actually in use at activation time.
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ACTIVATION,))
    candidate = version(conn, candidate_id)
    if candidate["status"] == "active":
        # Retry without an activation receipt: no second swap is performed.
        return {"model_version": candidate, "replaced_label": None, "already_active": True}

    current = active_version(conn, lock=True)
    latest = conn.execute(
        "SELECT * FROM model_evaluations WHERE candidate_version_id=%s ORDER BY id DESC LIMIT 1",
        (candidate["id"],),
    ).fetchone()
    if latest is None:
        raise DomainError(409, "Candidate must pass a blind-test evaluation before activation")
    if latest["status"] != "accepted":
        raise DomainError(409, "Candidate evaluation was rejected: " + latest["decision_reason"])
    if latest["baseline_version_id"] != current["id"]:
        raise DomainError(
            409,
            "Evaluation baseline is no longer the active version; re-evaluate this candidate "
            "against the current production version before activation",
        )

    conn.execute(
        "UPDATE model_versions SET status='retired', retired_at=now() WHERE id=%s",
        (current["id"],),
    )
    promoted = conn.execute(
        "UPDATE model_versions SET status='active', activated_at=now() WHERE id=%s RETURNING *",
        (candidate["id"],),
    ).fetchone()
    return {"model_version": promoted, "replaced_label": current["label"], "already_active": False}
