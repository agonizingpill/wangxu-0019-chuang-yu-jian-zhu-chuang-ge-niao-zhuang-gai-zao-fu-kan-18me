"""Mount the catalog, patrol, screening, intervention, follow-up and model APIs."""
from fastapi import APIRouter

from domain import (
    model_routes,
    patrol_routes,
    report_routes,
    retrofit_routes,
    risk_routes,
    site_routes,
)

router = APIRouter()
for section in (
    site_routes, patrol_routes, risk_routes, model_routes,
    retrofit_routes, report_routes,
):
    router.include_router(section.router)
