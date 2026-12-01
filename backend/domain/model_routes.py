"""Expose blind-test intake and the model version evaluation/promotion APIs."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain.model_versions import (
    BlindTestInput,
    CandidateInput,
    activate,
    evaluation,
    evaluate,
    latest_evaluation,
    list_versions,
    blind_records,
    register_blind,
    register_candidate,
)

router = APIRouter(tags=["Model versions"])


@router.post("/blind-test-records", status_code=201)
def add_blind(body: BlindTestInput, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return register_blind(conn, body)


@router.get("/blind-test-records")
def view_blind(_actor=Depends(allow())):
    with transaction() as conn:
        return {"records": blind_records(conn)}


@router.post("/model-versions", status_code=201)
def add_candidate(body: CandidateInput, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return register_candidate(conn, body)


@router.get("/model-versions")
def versions(_actor=Depends(allow())):
    with transaction() as conn:
        return {"versions": list_versions(conn)}


@router.post("/model-versions/{version_id}/evaluation", status_code=201)
def run_evaluation(version_id: int, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return evaluate(conn, version_id)


@router.get("/model-versions/{version_id}/evaluation")
def get_latest_evaluation(version_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return latest_evaluation(conn, version_id)


@router.get("/model-evaluations/{evaluation_id}")
def get_evaluation(evaluation_id: int, _actor=Depends(allow())):
    with transaction() as conn:
        return evaluation(conn, evaluation_id)


@router.post("/model-versions/{version_id}/activation")
def promote(version_id: int, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return activate(conn, version_id)
