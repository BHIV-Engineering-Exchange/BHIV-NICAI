"""
v1_routes.py
NI-01 Day 2: Governed Versioned (/v1) API for NICAI.

Implements:
- POST /v1/nicai/weather/evaluate
- POST /v1/nicai/classify

Reuses existing validator.validate_signal and sanskar_engine.analyze_signal
without duplicating business logic or fabricating live weather/vessel feeds.
"""

from datetime import datetime, timezone
import hmac
import os
from typing import Any, Dict, Optional
import uuid

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from replay_engine import record_trace_stage, verify_replay
from sanskar_engine import analyze_signal
from validator import validate_signal

v1_router = APIRouter(prefix="/v1/nicai", tags=["nicai-v1"])

DEFAULT_STALE_MINUTES = int(os.getenv("NICAI_STALE_THRESHOLD_MINUTES", "60"))

DEFAULT_AUTHORISED_WEATHER_SOURCES = frozenset({
    "open-meteo",
    "src-open-meteo-current-weather",
    "masterdb-open-meteo",
})
DEFAULT_AUTHORISED_CLASSIFY_SOURCES = frozenset({
    "svacs",
})


def _get_authorised_sources(capability: str) -> frozenset[str]:
    base = (
        DEFAULT_AUTHORISED_WEATHER_SOURCES
        if capability == "weather"
        else DEFAULT_AUTHORISED_CLASSIFY_SOURCES
    )
    extra_raw = os.getenv("NICAI_AUTHORISED_SOURCES", "")
    extra = {item.strip().lower() for item in extra_raw.split(",") if item.strip()}
    return base | extra


def _is_authorised_source(source: Optional[str], capability: str) -> bool:
    if not source or not source.strip():
        return False
    return source.strip().lower() in _get_authorised_sources(capability)


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------
class WeatherEvaluateRequest(BaseModel):
    trace_id: Optional[str] = None
    geographic_id: str = Field(..., description="Stable canonical geographic/waterbody ID")
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    feature_type: str = "temperature"
    value: Optional[float] = None
    dataset_id: str = "DS_WEATHER"
    source: Optional[str] = None
    permission_licence: Optional[str] = None
    observation_time: Optional[str] = None
    forecast_time: Optional[str] = None
    coverage: Optional[str] = None
    limitations: Optional[str] = None
    cadence_minutes: Optional[int] = None
    requested_by_role: str = "district_admin"


class ClassifyV1Request(BaseModel):
    trace_id: Optional[str] = None
    geographic_id: str = Field(..., description="Stable canonical geographic/waterbody ID")
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    vessel_type: str
    confidence_score: float
    dominant_freq_hz: float
    anomaly_flag: bool = False
    source: str = "svacs"
    permission_licence: Optional[str] = None
    observation_time: Optional[str] = None
    coverage: Optional[str] = None
    limitations: Optional[str] = None


# ---------------------------------------------------------------------------
# Helpers (Auth, Geography, Freshness, Error Envelope)
# ---------------------------------------------------------------------------
def _resolve_trace_id(trace_id: Optional[str], prefix: str = "TRACE") -> str:
    cleaned = (trace_id or "").strip()
    return cleaned if cleaned else f"{prefix}_{uuid.uuid4().hex[:12]}"


def _error_json(
    status_code: int,
    error_code: str,
    message: str,
    trace_id: str,
    extra: Optional[Dict[str, Any]] = None,
) -> JSONResponse:
    payload: Dict[str, Any] = {
        "api_version": "v1",
        "status": "ERROR",
        "error_code": error_code,
        "detail": message,
        "trace_id": trace_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    if extra:
        payload.update(extra)
    return JSONResponse(status_code=status_code, content=payload)


def verify_auth_boundary(
    authorization: Optional[str] = Header(default=None),
) -> Optional[JSONResponse]:
    """
    Environment-configurable auth boundary pending Raj/MDU/GC VAJRA vs JWT contract.
    Fails closed when NICAI_AUTH_REQUIRED=true or NICAI_ENV=production.
    """
    env_mode = os.getenv("NICAI_ENV", "development").strip().lower()
    auth_required_raw = os.getenv("NICAI_AUTH_REQUIRED", "").strip().lower()
    auth_required = env_mode == "production" or auth_required_raw in {"1", "true", "yes"}

    if not auth_required:
        return None

    expected_token = os.getenv("NICAI_AUTH_TOKEN", "")
    if not expected_token:
        return _error_json(
            503,
            "AUTH_NOT_CONFIGURED",
            "Authentication is required but NICAI_AUTH_TOKEN is not configured.",
            _resolve_trace_id(None, "AUTH"),
        )

    if not authorization or not authorization.startswith("Bearer "):
        return _error_json(
            401,
            "UNAUTHORIZED",
            "Missing or invalid Bearer token.",
            _resolve_trace_id(None, "AUTH"),
        )

    provided = authorization[len("Bearer "):].strip()
    if not hmac.compare_digest(provided, expected_token):
        return _error_json(
            401,
            "UNAUTHORIZED",
            "Invalid authentication credentials.",
            _resolve_trace_id(None, "AUTH"),
        )

    return None


def _validate_geography(
    geographic_id: str,
    latitude: Optional[float],
    longitude: Optional[float],
) -> Optional[str]:
    geo = (geographic_id or "").strip()
    if not geo or geo.lower() in {"unknown", "null", "none", "n/a"}:
        return "Missing or invalid geographic_id."
    if latitude is not None and not (-90.0 <= latitude <= 90.0):
        return "latitude must be between -90 and 90."
    if longitude is not None and not (-180.0 <= longitude <= 180.0):
        return "longitude must be between -180 and 180."
    return None


def _parse_iso_utc(ts_str: str) -> Optional[datetime]:
    try:
        normalized = ts_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def _compute_freshness(
    observation_time: Optional[str],
    cadence_minutes: Optional[int],
) -> Dict[str, Any]:
    threshold = cadence_minutes if cadence_minutes and cadence_minutes > 0 else DEFAULT_STALE_MINUTES
    if not observation_time:
        return {
            "valid": False,
            "freshness_minutes": None,
            "is_stale": True,
            "reason": "Missing observation_time.",
        }
    obs_dt = _parse_iso_utc(observation_time)
    if obs_dt is None:
        return {
            "valid": False,
            "freshness_minutes": None,
            "is_stale": True,
            "reason": "Invalid ISO-8601 observation_time.",
        }
    now_utc = datetime.now(timezone.utc)
    age_minutes = max(0, int((now_utc - obs_dt).total_seconds() // 60))
    return {
        "valid": True,
        "freshness_minutes": age_minutes,
        "is_stale": age_minutes > threshold,
        "observation_utc": obs_dt.isoformat(),
    }


def _build_provenance(
    source: Optional[str],
    permission_licence: Optional[str],
    retrieval_time: str,
    observation_time: Optional[str],
    forecast_time: Optional[str],
    freshness_minutes: Optional[int],
    is_stale: bool,
    coverage: Optional[str],
    confidence: Any,
    limitations: Optional[str],
) -> Dict[str, Any]:
    return {
        "source": source,
        "permission_licence": permission_licence or "UNSPECIFIED",
        "retrieval_time": retrieval_time,
        "observation_time": observation_time,
        "forecast_time": forecast_time,
        "freshness_minutes": freshness_minutes,
        "is_stale": is_stale,
        "coverage": coverage or "UNSPECIFIED",
        "confidence": confidence,
        "limitations": limitations or "None declared",
    }


# ---------------------------------------------------------------------------
# Readiness Check (D9)
# ---------------------------------------------------------------------------
def get_readiness_status() -> JSONResponse:
    """
    Reports application & dependency readiness separately from static /health.
    Never reports unavailable DATA-01 upstream sources as healthy live data.
    """
    datasets_ok = os.path.exists("datasets.json")
    weather_source = os.getenv("NICAI_WEATHER_SOURCE_URL", "").strip()
    vessel_feed = os.getenv("NICAI_VESSEL_FEED_URL", "").strip()

    env_mode = os.getenv("NICAI_ENV", "development").strip().lower()
    auth_required = env_mode == "production" or os.getenv("NICAI_AUTH_REQUIRED", "").strip().lower() in {"1", "true", "yes"}
    auth_token_set = bool(os.getenv("NICAI_AUTH_TOKEN", "").strip())
    auth_ready = (not auth_required) or auth_token_set

    data_01_ready = bool(weather_source)
    overall_ready = datasets_ok and auth_ready and data_01_ready

    payload = {
        "api_version": "v1",
        "status": "ready" if overall_ready else "not_ready",
        "service": "NICAI Intelligence Engine",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "dependencies": {
            "datasets_registry": "AVAILABLE" if datasets_ok else "UNAVAILABLE",
            "auth_boundary": "READY" if auth_ready else "NOT_CONFIGURED",
            "data_01_weather": "AVAILABLE" if data_01_ready else "UNAVAILABLE",
            "data_01_vessel_movement": "AVAILABLE" if vessel_feed else "UNAVAILABLE",
        },
        "limitations": [] if data_01_ready else ["DATA-01 authorised weather source is not configured."],
    }
    return JSONResponse(status_code=200 if overall_ready else 503, content=payload)


@v1_router.get("/ready")
def ready_v1():
    return get_readiness_status()


@v1_router.get("/vessels/capabilities")
def vessel_capabilities_v1():
    """
    Explicitly declares the status of all four vessel capabilities (D13).
    Never claims live vessel movement without an authorised functioning feed.
    """
    vessel_feed = os.getenv("NICAI_VESSEL_FEED_URL", "").strip()
    return {
        "api_version": "v1",
        "service": "NICAI Intelligence Engine",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "capabilities": {
            "classification": {
                "status": "AVAILABLE",
                "endpoint": "POST /v1/nicai/classify",
                "limitations": "Acoustic classification only; does not establish live vessel movement.",
            },
            "identity_registry": {
                "status": "STUB_ONLY",
                "module": "maritime_registry_adapter.py",
                "limitations": "Payload wrapper stub only; no live Maritime Knowledge Registry connection.",
            },
            "lineage_fleet_history": {
                "status": "STUB_ONLY",
                "modules": ["vessel_lineage_adapter.py", "fleet_history_adapter.py"],
                "limitations": "Payload wrapper stubs only; no live lineage/history persistence.",
            },
            "live_movement": {
                "status": "AVAILABLE" if vessel_feed else "UNAVAILABLE",
                "limitations": "None declared." if vessel_feed else "DATA-01 pending: no authorised live vessel movement feed configured.",
            },
        },
    }


# ---------------------------------------------------------------------------
# Versioned Endpoints
# ---------------------------------------------------------------------------
@v1_router.post("/weather/evaluate")
def evaluate_weather_v1(
    req: WeatherEvaluateRequest,
    auth_error: Optional[JSONResponse] = Depends(verify_auth_boundary),
):
    if auth_error is not None:
        return auth_error

    trace_id = _resolve_trace_id(req.trace_id, "TRACE_W")
    retrieval_time = datetime.now(timezone.utc).isoformat()

    geo_err = _validate_geography(req.geographic_id, req.latitude, req.longitude)
    if geo_err:
        return _error_json(400, "INVALID_GEOGRAPHIC_ID", geo_err, trace_id)

    # Do not fabricate live weather data when DATA-01 authorised source/timestamp is missing
    if not req.source or not req.source.strip() or not req.observation_time:
        provenance = _build_provenance(
            source=req.source,
            permission_licence=req.permission_licence,
            retrieval_time=retrieval_time,
            observation_time=req.observation_time,
            forecast_time=req.forecast_time,
            freshness_minutes=None,
            is_stale=True,
            coverage=req.coverage,
            confidence="UNAVAILABLE",
            limitations=req.limitations or "DATA-01 pending: authorised live weather source or observation_time not provided.",
        )
        return _error_json(
            503,
            "UPSTREAM_SOURCE_UNAVAILABLE",
            "Authorised weather source or observation_time is unavailable; synthetic fallback is blocked.",
            trace_id,
            extra={
                "geographic_id": req.geographic_id.strip(),
                "capability": "weather",
                "availability_state": "UNAVAILABLE",
                "provenance": provenance,
            },
        )

    if not _is_authorised_source(req.source, "weather"):
        provenance = _build_provenance(
            source=req.source.strip(),
            permission_licence=req.permission_licence,
            retrieval_time=retrieval_time,
            observation_time=req.observation_time,
            forecast_time=req.forecast_time,
            freshness_minutes=None,
            is_stale=True,
            coverage=req.coverage,
            confidence="UNAVAILABLE",
            limitations=req.limitations or f"Source '{req.source.strip()}' is not in the authorised NICAI source register.",
        )
        return _error_json(
            403,
            "UNAUTHORISED_SOURCE",
            f"Source '{req.source.strip()}' is not registered in the authorised NICAI source register.",
            trace_id,
            extra={
                "geographic_id": req.geographic_id.strip(),
                "capability": "weather",
                "availability_state": "UNAVAILABLE",
                "provenance": provenance,
            },
        )

    freshness = _compute_freshness(req.observation_time, req.cadence_minutes)
    if not freshness["valid"]:
        return _error_json(400, "INVALID_OBSERVATION_TIME", freshness["reason"], trace_id)

    if req.value is None:
        return _error_json(400, "MISSING_MEASUREMENT_VALUE", "value is required for weather evaluation.", trace_id)

    signal = {
        "signal_id": trace_id,
        "trace_id": trace_id,
        "timestamp": freshness["observation_utc"],
        "latitude": req.latitude if req.latitude is not None else 0.0,
        "longitude": req.longitude if req.longitude is not None else 0.0,
        "feature_type": req.feature_type,
        "value": req.value,
        "dataset_id": req.dataset_id,
        "source": req.source.strip(),
    }

    validation = validate_signal(signal)
    record_trace_stage("validation_logs.json", "VALIDATION", trace_id, 1, validation)
    intelligence = analyze_signal(signal)
    intelligence["trace_id"] = trace_id
    record_trace_stage("anomaly_logs.json", "ANALYSIS", trace_id, 2, intelligence)

    availability_state = "STALE" if freshness["is_stale"] else "LIVE"
    provenance = _build_provenance(
        source=req.source.strip(),
        permission_licence=req.permission_licence,
        retrieval_time=retrieval_time,
        observation_time=freshness["observation_utc"],
        forecast_time=req.forecast_time,
        freshness_minutes=freshness["freshness_minutes"],
        is_stale=freshness["is_stale"],
        coverage=req.coverage,
        confidence=intelligence.get("confidence", 0.0),
        limitations=req.limitations,
    )

    return {
        "api_version": "v1",
        "status": "SUCCESS",
        "trace_id": trace_id,
        "geographic_id": req.geographic_id.strip(),
        "capability": "weather",
        "timestamp": retrieval_time,
        "availability_state": availability_state,
        "data": {
            "risk_level": intelligence.get("risk_level", "LOW"),
            "condition": intelligence.get("explanation"),
            "validation_state": validation.get("status"),
            "recommendation_signal": intelligence.get("recommendation_signal"),
            "validation": validation,
            "intelligence": intelligence,
        },
        "provenance": provenance,
    }


@v1_router.post("/classify")
def classify_v1(
    req: ClassifyV1Request,
    auth_error: Optional[JSONResponse] = Depends(verify_auth_boundary),
):
    if auth_error is not None:
        return auth_error

    trace_id = _resolve_trace_id(req.trace_id, "TRACE_C")
    retrieval_time = datetime.now(timezone.utc).isoformat()

    geo_err = _validate_geography(req.geographic_id, req.latitude, req.longitude)
    if geo_err:
        return _error_json(400, "INVALID_GEOGRAPHIC_ID", geo_err, trace_id)

    if not req.source or not req.source.strip():
        return _error_json(
            503,
            "UPSTREAM_SOURCE_UNAVAILABLE",
            "Authorised classification source is unavailable.",
            trace_id,
            extra={
                "geographic_id": req.geographic_id.strip(),
                "capability": "vessel_classification",
                "availability_state": "UNAVAILABLE",
            },
        )

    if not _is_authorised_source(req.source, "classify"):
        return _error_json(
            403,
            "UNAUTHORISED_SOURCE",
            f"Source '{req.source.strip()}' is not registered in the authorised NICAI classification source register.",
            trace_id,
            extra={
                "geographic_id": req.geographic_id.strip(),
                "capability": "vessel_classification",
                "availability_state": "UNAVAILABLE",
            },
        )

    if not (0.0 <= req.confidence_score <= 1.0):
        return _error_json(400, "INVALID_CONFIDENCE_SCORE", "confidence_score must be between 0.0 and 1.0.", trace_id)

    if req.observation_time:
        freshness = _compute_freshness(req.observation_time, None)
        if not freshness["valid"]:
            return _error_json(400, "INVALID_OBSERVATION_TIME", freshness["reason"], trace_id)
        obs_time = freshness["observation_utc"]
        freshness_minutes = freshness["freshness_minutes"]
        is_stale = freshness["is_stale"]
    else:
        obs_time = retrieval_time
        freshness_minutes = 0
        is_stale = False

    signal = {
        "trace_id": trace_id,
        "signal_id": trace_id,
        "timestamp": obs_time,
        "value": req.confidence_score,
        "asset_id": req.vessel_type,
        "feature_type": "acoustic",
        "dataset_id": "svacs",
        "signal_type": "acoustic_detection",
        "source": req.source.strip(),
        "metadata": {
            "dominant_freq_hz": req.dominant_freq_hz,
            "anomaly_flag": req.anomaly_flag,
        },
        "state": "live",
        "latitude": req.latitude if req.latitude is not None else 0.0,
        "longitude": req.longitude if req.longitude is not None else 0.0,
    }

    try:
        validation_result = validate_signal(signal)
        record_trace_stage("validation_logs.json", "VALIDATION", trace_id, 1, validation_result)
        intelligence = analyze_signal(signal)
        if intelligence.get("status") == "ERROR":
            return _error_json(
                500,
                "CLASSIFICATION_FAILED",
                intelligence.get("reason", "Classification engine error."),
                trace_id,
            )
        intelligence["trace_id"] = trace_id
        intelligence["validation_status"] = validation_result["status"]
        record_trace_stage("anomaly_logs.json", "ANALYSIS", trace_id, 2, intelligence)
    except Exception as exc:
        return _error_json(500, "CLASSIFICATION_FAILED", str(exc), trace_id)

    availability_state = "STALE" if is_stale else "LIVE"
    provenance = _build_provenance(
        source=req.source.strip(),
        permission_licence=req.permission_licence,
        retrieval_time=retrieval_time,
        observation_time=obs_time,
        forecast_time=None,
        freshness_minutes=freshness_minutes,
        is_stale=is_stale,
        coverage=req.coverage,
        confidence=req.confidence_score,
        limitations=req.limitations or "Acoustic classification only; does not establish live vessel movement.",
    )

    return {
        "api_version": "v1",
        "status": "SUCCESS",
        "trace_id": trace_id,
        "geographic_id": req.geographic_id.strip(),
        "capability": "vessel_classification",
        "timestamp": retrieval_time,
        "availability_state": availability_state,
        "data": {
            "vessel_type": req.vessel_type,
            "validation": validation_result,
            "intelligence_event": intelligence,
        },
        "provenance": provenance,
    }


@v1_router.get("/trace/{trace_id}")
def replay_trace_v1(
    trace_id: str,
    auth_error: Optional[JSONResponse] = Depends(verify_auth_boundary),
):
    """Strictly read-only trace replay verification for /v1 requests."""
    if auth_error is not None:
        return auth_error

    cleaned_id = (trace_id or "").strip()
    if not cleaned_id or cleaned_id.lower() in {"unknown", "null", "none", "n/a"}:
        return _error_json(400, "INVALID_TRACE_ID", "Missing or invalid trace_id.", "TRACE_INVALID")

    replay = verify_replay(cleaned_id)
    if replay.get("replay_status") == "NOT_FOUND":
        return _error_json(
            404,
            "TRACE_NOT_FOUND",
            f"No trace entries found for trace_id '{cleaned_id}'.",
            cleaned_id,
            extra={"replay": replay},
        )

    return {
        "api_version": "v1",
        "status": "SUCCESS",
        "trace_id": cleaned_id,
        "read_only": True,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "replay": replay,
    }
