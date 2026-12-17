from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .schemas import ActionResponse, StartScanRequest
from .services import DashboardService

router = APIRouter()


def get_service(request: Request) -> DashboardService:
    svc = getattr(request.app.state, "service", None)
    if svc is None:
        svc = DashboardService()
        request.app.state.service = svc
    return svc


def _local_only(request: Request) -> None:
    client = request.client.host if request.client else None
    if client not in ("127.0.0.1", "::1", "localhost", "testclient", None):
        raise HTTPException(status_code=403, detail="Local access only")


def _same_origin_guard(request: Request) -> None:
    # Basic CSRF hardening for browser-triggered state changes.
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin:
        return  # allow non-browser/local tools
    allowed = {f"http://{host}", f"https://{host}"}
    if origin not in allowed:
        raise HTTPException(status_code=403, detail="Cross-origin request blocked")


@router.get("/api/status")
def api_status(request: Request):
    _local_only(request)
    return get_service(request).get_status()


@router.get("/api/statistics")
def api_statistics(request: Request, top_extensions: int = Query(10, ge=1, le=50), top_courses: int = Query(20, ge=1, le=200)):
    _local_only(request)
    return get_service(request).get_statistics(top_extensions=top_extensions, top_courses=top_courses)


@router.get("/api/logs")
def api_logs(request: Request, limit: int = Query(100, ge=1, le=1000)):
    _local_only(request)
    return get_service(request).get_logs(limit=limit)


@router.get("/api/errors")
def api_errors(request: Request, limit: int = Query(100, ge=1, le=500)):
    _local_only(request)
    return get_service(request).get_errors(limit=limit)


@router.get("/api/reports/summary")
def api_report_summary(request: Request):
    _local_only(request)
    data = get_service(request).get_reports_summary()
    return data.get("inventory_summary") or {"error": "inventory_summary.json not found"}


@router.get("/api/reports/validation")
def api_report_validation(request: Request):
    _local_only(request)
    data = get_service(request).get_reports_summary()
    return data.get("validation_report") or {"error": "validation_report.json not found"}


@router.get("/api/reports/extensions")
def api_report_extensions(request: Request):
    _local_only(request)
    data = get_service(request).get_reports_summary()
    return data.get("extension_statistics") or {"error": "extension_statistics.json not found"}


@router.get("/api/disk")
def api_disk(request: Request):
    _local_only(request)
    return get_service(request).get_disk_info()


@router.post("/api/scan/start", response_model=ActionResponse)
def api_scan_start(payload: StartScanRequest, request: Request):
    _local_only(request)
    _same_origin_guard(request)
    try:
        result = get_service(request).start_scan(fresh=payload.fresh, confirm_fresh=payload.confirm_fresh)
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except NotADirectoryError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to start scan: {e}")
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/scan/pause", response_model=ActionResponse)
def api_scan_pause(request: Request):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).request_pause()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/scan/resume", response_model=ActionResponse)
def api_scan_resume(request: Request):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).resume_scan()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/scan/stop", response_model=ActionResponse)
def api_scan_stop(request: Request):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).request_stop()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/export", response_model=ActionResponse)
def api_export(request: Request, kind: str = Query("all")):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).export_all(kind=kind)
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/validate", response_model=ActionResponse)
def api_validate(request: Request):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).run_validation()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result


@router.post("/api/reports/generate", response_model=ActionResponse)
def api_generate_reports(request: Request):
    _local_only(request)
    _same_origin_guard(request)
    result = get_service(request).generate_report_files()
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result)
    return result
