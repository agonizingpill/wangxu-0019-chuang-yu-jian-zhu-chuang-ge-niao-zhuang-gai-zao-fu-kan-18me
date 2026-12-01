"""Persist effort-normalized screening estimates for a measured untreated pane.

Each screening is pinned at acceptance time to the model version then in
production, so a later promotion never changes an in-flight job or an issued
result (already accepted screenings keep using the version they were taken on).
"""
from pydantic import BaseModel, Field

from core.errors import DomainError
from core.jobs import enqueue
from domain.catalog import pane
from domain.model_versions import active_version, provision_baseline
from domain.references import cohort
from domain.risk_model import fit_model, predict


class ScreenInput(BaseModel):
    exposure_minutes: int = Field(ge=60, le=3600)


def queue_screening(conn, code, body):
    pane(conn, code)
    # Materialize the baseline on first use and pin the active version now.
    active = provision_baseline(conn)
    return enqueue(
        conn, "screen_facade",
        {"code": code, "minutes": body.exposure_minutes, "model_version_id": active["id"]},
    )


def screening(conn, code, screen_id):
    row = conn.execute(
        "SELECT s.*, v.label AS model_label FROM pane_screenings s "
        "JOIN model_versions v ON v.id=s.model_version_id "
        "WHERE s.pane_code=%s AND s.id=%s", (code, screen_id),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Screening estimate not found for this pane")
    return view(row)


def view(row):
    rate = row["predicted_incidents"] * 100 / row["exposure_minutes"]
    return {**row, "incidents_per_100_minutes": rate, "priority": rate >= .50}


def calculate(conn, code, minutes, model_version_id=None):
    measured = pane(conn, code)
    # Legacy jobs created before versioning existed fall back to the active one.
    pinned = active_version(conn) if model_version_id is None else _pinned(conn, model_version_id)
    evidence, digest = cohort(conn)
    matching_exposures = [row["exposure_minutes"] for row in evidence if row["glazing"] == measured["glazing"]]
    if not min(matching_exposures) <= minutes <= max(matching_exposures):
        raise DomainError(409, "Requested effort is outside the training range for this glazing")
    # The pinned version governs the model parameters; the screening still
    # records the exact cohort digest it was fitted on for audit. Reference
    # data accumulating between enqueue and processing must not block an
    # already accepted screening.
    counts = [row["incidents"] for row in evidence]
    model = fit_model(evidence, counts, pinned["params"])
    projected = predict(model, measured, minutes)
    row = conn.execute(
        "INSERT INTO pane_screenings "
        "(pane_code,exposure_minutes,predicted_incidents,training_digest,training_count,model_version_id) "
        "VALUES (%s,%s,%s,%s,%s,%s) "
        "RETURNING id,pane_code,exposure_minutes,predicted_incidents,training_digest,training_count,model_version_id",
        (code, minutes, projected, digest, len(evidence), pinned["id"]),
    ).fetchone()
    row["model_label"] = pinned["label"]
    return view(row)


def _pinned(conn, model_version_id):
    row = conn.execute("SELECT * FROM model_versions WHERE id=%s", (model_version_id,)).fetchone()
    if row is None:
        raise DomainError(409, "Pinned model version no longer exists")
    return row
