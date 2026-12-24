from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient

from main import app
import v1_routes

client = TestClient(app)


def _recent_iso(minutes_ago: int = 5) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


def test_health_endpoint():
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "healthy"
    assert body["service"] == "NICAI Intelligence Engine"


def test_dashboard_endpoint():
    res = client.get("/dashboard")
    assert res.status_code == 200
    assert "NICAI Dashboard" in res.text


def test_backward_compatibility_nicai_evaluate():
    payload = [
        {
            "signal_id": "SIG_COMPAT_1",
            "trace_id": "TRACE_COMPAT_1",
            "timestamp": _recent_iso(2),
            "latitude": 19.07,
            "longitude": 72.87,
            "feature_type": "temperature",
            "value": 30.0,
            "dataset_id": "DS_WEATHER",
        }
    ]
    res = client.post("/nicai/evaluate", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "SUCCESS"
    assert len(body["results"]) == 1
    assert body["results"][0]["trace_id"] == "TRACE_COMPAT_1"


def test_v1_weather_success_fresh_data():
    payload = {
        "trace_id": "TRACE_V1_FRESH",
        "geographic_id": "MMR-THANE-CREEK-01",
        "latitude": 19.15,
        "longitude": 72.98,
        "feature_type": "temperature",
        "value": 31.5,
        "dataset_id": "DS_WEATHER",
        "source": "Open-Meteo",
        "permission_licence": "GOV-TEST",
        "observation_time": _recent_iso(10),
        "coverage": "MMR",
        "limitations": "Test observation",
    }
    res = client.post("/v1/nicai/weather/evaluate", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["api_version"] == "v1"
    assert body["status"] == "SUCCESS"
    assert body["trace_id"] == "TRACE_V1_FRESH"
    assert body["geographic_id"] == "MMR-THANE-CREEK-01"
    assert body["availability_state"] == "LIVE"
    assert body["provenance"]["is_stale"] is False
    assert body["provenance"]["freshness_minutes"] >= 0
    assert body["provenance"]["source"] == "Open-Meteo"


def test_v1_weather_stale_data():
    payload = {
        "trace_id": "TRACE_V1_STALE",
        "geographic_id": "MMR-THANE-CREEK-01",
        "feature_type": "temperature",
        "value": 36.0,
        "dataset_id": "DS_WEATHER",
        "source": "Open-Meteo",
        "observation_time": _recent_iso(180),
        "cadence_minutes": 60,
    }
    res = client.post("/v1/nicai/weather/evaluate", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["availability_state"] == "STALE"
    assert body["provenance"]["is_stale"] is True
    assert body["provenance"]["freshness_minutes"] >= 179


def test_v1_weather_missing_provenance_source():
    payload = {
        "trace_id": "TRACE_V1_NOSOURCE",
        "geographic_id": "MMR-THANE-CREEK-01",
        "value": 30.0,
    }
    res = client.post("/v1/nicai/weather/evaluate", json=payload)
    assert res.status_code == 503
    body = res.json()
    assert body["error_code"] == "UPSTREAM_SOURCE_UNAVAILABLE"
    assert body["availability_state"] == "UNAVAILABLE"
    assert body["provenance"]["is_stale"] is True


def test_v1_weather_missing_or_invalid_geographic_id():
    payload = {
        "geographic_id": "unknown",
        "source": "Open-Meteo",
        "observation_time": _recent_iso(5),
        "value": 30.0,
    }
    res = client.post("/v1/nicai/weather/evaluate", json=payload)
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_GEOGRAPHIC_ID"


def test_v1_weather_invalid_input():
    res = client.post("/v1/nicai/weather/evaluate", json={})
    assert res.status_code == 422


def test_v1_classify_success():
    payload = {
        "trace_id": "TRACE_CLS_1",
        "geographic_id": "NW53-KOLSHET-01",
        "latitude": 19.23,
        "longitude": 72.99,
        "vessel_type": "cargo_vessel",
        "confidence_score": 0.88,
        "dominant_freq_hz": 120.5,
        "anomaly_flag": False,
        "observation_time": _recent_iso(3),
    }
    res = client.post("/v1/nicai/classify", json=payload)
    assert res.status_code == 200
    body = res.json()
    assert body["api_version"] == "v1"
    assert body["capability"] == "vessel_classification"
    assert body["trace_id"] == "TRACE_CLS_1"
    assert body["data"]["validation"]["status"] == "ALLOW"
    assert body["data"]["intelligence_event"]["validation_status"] == "ALLOW"


def test_v1_classify_failure_invalid_confidence():
    payload = {
        "geographic_id": "NW53-KOLSHET-01",
        "vessel_type": "cargo_vessel",
        "confidence_score": 1.5,
        "dominant_freq_hz": 120.5,
    }
    res = client.post("/v1/nicai/classify", json=payload)
    assert res.status_code == 400
    assert res.json()["error_code"] == "INVALID_CONFIDENCE_SCORE"


def test_v1_classify_engine_error_handling(monkeypatch):
    def _boom(_signal):
        return {"status": "ERROR", "reason": "Simulated engine failure"}

    monkeypatch.setattr(v1_routes, "analyze_signal", _boom)
    payload = {
        "trace_id": "TRACE_CLS_ERR",
        "geographic_id": "NW53-KOLSHET-01",
        "vessel_type": "cargo_vessel",
        "confidence_score": 0.8,
        "dominant_freq_hz": 100.0,
    }
    res = client.post("/v1/nicai/classify", json=payload)
    assert res.status_code == 500
    body = res.json()
    assert body["error_code"] == "CLASSIFICATION_FAILED"
    assert body["trace_id"] == "TRACE_CLS_ERR"


def test_v1_authentication_boundary(monkeypatch):
    monkeypatch.setenv("NICAI_AUTH_REQUIRED", "true")
    monkeypatch.setenv("NICAI_AUTH_TOKEN", "test-secret-token")

    payload = {
        "geographic_id": "MMR-THANE-CREEK-01",
        "source": "Open-Meteo",
        "observation_time": _recent_iso(5),
        "value": 30.0,
    }

    # Missing token -> 401
    res_missing = client.post("/v1/nicai/weather/evaluate", json=payload)
    assert res_missing.status_code == 401
    assert res_missing.json()["error_code"] == "UNAUTHORIZED"

    # Wrong token -> 401
    res_bad = client.post(
        "/v1/nicai/weather/evaluate",
        json=payload,
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert res_bad.status_code == 401

    # Valid token -> 200
    res_ok = client.post(
        "/v1/nicai/weather/evaluate",
        json=payload,
        headers={"Authorization": "Bearer test-secret-token"},
    )
    assert res_ok.status_code == 200


# ---------------------------------------------------------------------------
# D4, D5, D6, D9 Regression Tests
# ---------------------------------------------------------------------------
def test_d4_rejects_invalid_coordinates_and_timestamps():
    res_coords = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "T3",
                "timestamp": _recent_iso(5),
                "latitude": 999,
                "longitude": -500,
                "feature_type": "temperature",
                "value": 25,
                "dataset_id": "DS_WEATHER",
            }
        ],
    )
    assert res_coords.status_code == 200
    assert res_coords.json()["results"][0]["status"] == "REJECT"

    res_ts = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "T2",
                "timestamp": "x",
                "latitude": 19.07,
                "longitude": 72.87,
                "feature_type": "temperature",
                "value": 25,
                "dataset_id": "DS_WEATHER",
            }
        ],
    )
    assert res_ts.status_code == 200
    assert res_ts.json()["results"][0]["status"] == "REJECT"


def test_d5_normalized_scores_and_raw_value_preserved():
    res = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "T1_D5",
                "timestamp": _recent_iso(5),
                "latitude": 19.07,
                "longitude": 72.87,
                "feature_type": "temperature",
                "value": 41.0,
                "dataset_id": "DS_WEATHER",
            }
        ],
    )
    assert res.status_code == 200
    analysis = res.json()["results"][0]["analysis"]
    assert analysis["raw_value"] == 41.0
    assert 0.0 <= analysis["confidence"] <= 1.0
    assert 0.0 <= analysis["anomaly_score"] <= 1.0
    assert analysis["scoring_mode"] == "rule_band_v1"


def test_d6_unique_trace_id_and_no_trace_unknown():
    base = {
        "signal_id": "T1",
        "timestamp": _recent_iso(5),
        "latitude": 19.07,
        "longitude": 72.87,
        "feature_type": "temperature",
        "dataset_id": "DS_WEATHER",
    }
    r1 = client.post("/nicai/evaluate", json=[{**base, "value": 35.0}])
    r2 = client.post("/nicai/evaluate", json=[{**base, "value": 40.0}])
    t1 = r1.json()["results"][0]["trace_id"]
    t2 = r2.json()["results"][0]["trace_id"]
    assert t1 != t2
    assert t1 == r1.json()["results"][0]["analysis"]["trace_id"]
    assert "TRACE_UNKNOWN" not in t1 and "TRACE_UNKNOWN" not in t2


def test_d9_readiness_reports_data_01_unavailable(monkeypatch):
    monkeypatch.delenv("NICAI_WEATHER_SOURCE_URL", raising=False)
    for path in ("/ready", "/v1/nicai/ready"):
        res = client.get(path)
        assert res.status_code == 503
        body = res.json()
        assert body["status"] == "not_ready"
        assert body["dependencies"]["data_01_weather"] == "UNAVAILABLE"

    monkeypatch.setenv("NICAI_WEATHER_SOURCE_URL", "https://example.invalid/weather")
    res_ready = client.get("/v1/nicai/ready")
    assert res_ready.status_code == 200
    assert res_ready.json()["status"] == "ready"


def test_d13_vessel_capabilities_explicit_status(monkeypatch):
    monkeypatch.delenv("NICAI_VESSEL_FEED_URL", raising=False)
    res = client.get("/v1/nicai/vessels/capabilities")
    assert res.status_code == 200
    caps = res.json()["capabilities"]
    assert caps["classification"]["status"] == "AVAILABLE"
    assert caps["identity_registry"]["status"] == "STUB_ONLY"
    assert caps["lineage_fleet_history"]["status"] == "STUB_ONLY"
    assert caps["live_movement"]["status"] == "UNAVAILABLE"


def test_v1_weather_rejects_unauthorised_caller_source(monkeypatch):
    monkeypatch.delenv("NICAI_AUTHORISED_SOURCES", raising=False)
    for bad_source in ("arbitrary_unregistered_source", "fake_csv_source", "TEST_AUTH_SOURCE"):
        res = client.post(
            "/v1/nicai/weather/evaluate",
            json={
                "trace_id": "TRACE_UNAUTH_SRC",
                "geographic_id": "MMR-THANE-CREEK-01",
                "latitude": 19.15,
                "longitude": 72.98,
                "value": 30.0,
                "source": bad_source,
                "observation_time": _recent_iso(5),
            },
        )
        assert res.status_code == 403
        body = res.json()
        assert body["error_code"] == "UNAUTHORISED_SOURCE"
        assert body["availability_state"] == "UNAVAILABLE"
        assert body["provenance"]["is_stale"] is True


def test_v1_weather_accepts_registered_open_meteo_variants():
    for src in ("Open-Meteo", "src-open-meteo-current-weather", "masterdb-open-meteo"):
        res = client.post(
            "/v1/nicai/weather/evaluate",
            json={
                "geographic_id": "MMR-THANE-CREEK-01",
                "latitude": 19.15,
                "longitude": 72.98,
                "value": 31.0,
                "source": src,
                "observation_time": _recent_iso(5),
            },
        )
        assert res.status_code == 200
        assert res.json()["availability_state"] == "LIVE"


def test_v1_classify_svacs_and_rejects_unauthorised_source(monkeypatch):
    monkeypatch.delenv("NICAI_AUTHORISED_SOURCES", raising=False)
    res_ok = client.post(
        "/v1/nicai/classify",
        json={
            "geographic_id": "NW53-KOLSHET-01",
            "vessel_type": "cargo_vessel",
            "confidence_score": 0.9,
            "dominant_freq_hz": 120.0,
            "source": "SVACS",
            "observation_time": _recent_iso(2),
        },
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["availability_state"] == "LIVE"

    res_bad = client.post(
        "/v1/nicai/classify",
        json={
            "geographic_id": "NW53-KOLSHET-01",
            "vessel_type": "cargo_vessel",
            "confidence_score": 0.9,
            "dominant_freq_hz": 120.0,
            "source": "arbitrary_unregistered_source",
            "observation_time": _recent_iso(2),
        },
    )
    assert res_bad.status_code == 403
    assert res_bad.json()["error_code"] == "UNAUTHORISED_SOURCE"
    assert res_bad.json()["availability_state"] == "UNAVAILABLE"


# ---------------------------------------------------------------------------
# D8 (Legacy Routes) & D14 (Trace Replay) Regression Tests
# ---------------------------------------------------------------------------
def test_d8_legacy_evaluate_rejected_payload_not_success():
    res = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "D8_BAD",
                "timestamp": "not-a-timestamp",
                "latitude": 999,
                "longitude": -500,
                "feature_type": "temperature",
                "value": 25.0,
                "dataset_id": "DS_WEATHER",
            }
        ],
    )
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "REJECTED"
    assert body["results"][0]["status"] == "REJECT"


def test_d8_legacy_evaluate_partial_batch_status():
    res = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "D8_OK",
                "trace_id": "TRACE_D8_PARTIAL_OK",
                "timestamp": _recent_iso(5),
                "latitude": 19.07,
                "longitude": 72.87,
                "feature_type": "temperature",
                "value": 30.0,
                "dataset_id": "DS_WEATHER",
            },
            {
                "signal_id": "D8_BAD",
                "timestamp": "invalid-ts",
                "latitude": 19.07,
                "longitude": 72.87,
                "feature_type": "temperature",
                "value": 30.0,
                "dataset_id": "DS_WEATHER",
            },
        ],
    )
    assert res.status_code == 200
    assert res.json()["status"] == "PARTIAL"


def test_d8_legacy_action_validates_required_fields():
    res_bad = client.post("/action", json={})
    assert res_bad.status_code == 400

    res_ok = client.post(
        "/action",
        json={"trace_id": "TRACE_ACT_1", "action_type": "NOTIFY", "risk_level": "MEDIUM"},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["status"] == "SUCCESS"


def test_d14_v1_weather_trace_persistence_and_readonly_replay():
    import uuid

    unique_trace = f"TRACE_D14_V1_{uuid.uuid4().hex[:8]}"
    eval_res = client.post(
        "/v1/nicai/weather/evaluate",
        json={
            "trace_id": unique_trace,
            "geographic_id": "MMR-THANE-CREEK-01",
            "latitude": 19.15,
            "longitude": 72.98,
            "value": 31.0,
            "source": "Open-Meteo",
            "observation_time": _recent_iso(4),
        },
    )
    assert eval_res.status_code == 200

    r1 = client.get(f"/v1/nicai/trace/{unique_trace}")
    assert r1.status_code == 200
    b1 = r1.json()
    assert b1["api_version"] == "v1"
    assert b1["read_only"] is True
    assert b1["replay"]["found_stages"] == ["VALIDATION", "ANALYSIS"]
    assert b1["replay"]["sequence_chain"] == [1, 2]
    assert b1["replay"]["ordered_replay"] is True
    assert b1["replay"]["replay_status"] == "PARTIAL"

    # Calling replay a second time must be strictly read-only (no duplicate entries)
    r2 = client.get(f"/trace/{unique_trace}")
    assert r2.status_code == 200
    assert r2.json()["entries_count"] == 2


def test_d14_legacy_evaluate_trace_persistence_and_replay():
    import uuid

    unique_trace = f"TRACE_D14_LEG_{uuid.uuid4().hex[:8]}"
    eval_res = client.post(
        "/nicai/evaluate",
        json=[
            {
                "signal_id": "SIG_D14_LEG",
                "trace_id": unique_trace,
                "timestamp": _recent_iso(3),
                "latitude": 19.07,
                "longitude": 72.87,
                "feature_type": "temperature",
                "value": 29.0,
                "dataset_id": "DS_WEATHER",
            }
        ],
    )
    assert eval_res.status_code == 200
    replay_res = client.get(f"/trace/{unique_trace}")
    assert replay_res.status_code == 200
    body = replay_res.json()
    assert body["read_only"] is True
    assert body["found_stages"] == ["VALIDATION", "ANALYSIS", "PATTERN"]
    assert body["sequence_chain"] == [1, 2, 3]
    assert body["ordered_replay"] is True


def test_d14_unknown_trace_id_returns_404():
    res_legacy = client.get("/trace/TRACE_DOES_NOT_EXIST_999")
    assert res_legacy.status_code == 404
    assert res_legacy.json()["replay_status"] == "NOT_FOUND"

    res_v1 = client.get("/v1/nicai/trace/TRACE_DOES_NOT_EXIST_999")
    assert res_v1.status_code == 404
    assert res_v1.json()["error_code"] == "TRACE_NOT_FOUND"

