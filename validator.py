from datetime import datetime
import uuid

from schemas import required_fields
from dataset_registry import get_dataset
from utils import validate_output_schema

# OPTIONAL SAFE IMPORTS
try:
    from bucket_emitter import emit_bucket_artifact
    from telemetry_emitter import emit_telemetry
except ImportError:
    def emit_bucket_artifact(x): pass
    def emit_telemetry(a, b): pass


def _new_trace_id(signal=None):
    if isinstance(signal, dict):
        existing = signal.get("trace_id")
        if isinstance(existing, str) and existing.strip():
            return existing.strip()
    return f"TRACE_{uuid.uuid4().hex[:12]}"


def _is_valid_number(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool)


def _is_valid_timestamp(ts_val):
    if not isinstance(ts_val, str) or not ts_val.strip():
        return False
    try:
        datetime.fromisoformat(ts_val.strip().replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


# -------------------------------
# SAFE FLAG / REJECT FORMATTERS
# -------------------------------
def build_flag(reason, trace_id=None, signal=None):
    resolved_trace = trace_id or _new_trace_id(signal)
    result = {
        "signal_id": signal.get("signal_id") if isinstance(signal, dict) else None,
        "status": "FLAG",
        "confidence_score": 0.5,
        "trace_id": resolved_trace,
        "reason": str(reason)
    }

    try:
        validate_output_schema(result)
        emit_bucket_artifact(result)
        emit_telemetry(signal, result)
    except:
        pass

    return result


def build_reject(reason, trace_id=None, signal=None):
    resolved_trace = trace_id or _new_trace_id(signal)
    result = {
        "signal_id": signal.get("signal_id") if isinstance(signal, dict) else None,
        "status": "REJECT",
        "confidence_score": 0.0,
        "trace_id": resolved_trace,
        "reason": str(reason)
    }

    try:
        validate_output_schema(result)
        emit_bucket_artifact(result)
        emit_telemetry(signal, result)
    except:
        pass

    return result


# -------------------------------
# VALIDATE SINGLE SIGNAL
# -------------------------------
def validate_signal(signal):

    try:
        if not isinstance(signal, dict):
            return build_reject("Invalid signal format")

        trace_id = _new_trace_id(signal)

        # -------------------------------
        # REQUIRED FIELDS CHECK
        # -------------------------------
        for field in required_fields:
            if field not in signal or signal.get(field) in [None, ""]:
                return build_reject(f"Missing field: {field}", trace_id, signal)

        # -------------------------------
        # WGS84 COORDINATE & TIMESTAMP CHECK (D4)
        # -------------------------------
        lat = signal.get("latitude")
        lon = signal.get("longitude")
        if not _is_valid_number(lat) or not (-90.0 <= float(lat) <= 90.0):
            return build_reject("Invalid latitude: must be between -90 and 90", trace_id, signal)
        if not _is_valid_number(lon) or not (-180.0 <= float(lon) <= 180.0):
            return build_reject("Invalid longitude: must be between -180 and 180", trace_id, signal)

        if not _is_valid_timestamp(signal.get("timestamp")):
            return build_reject("Invalid timestamp: expected ISO-8601 format", trace_id, signal)

        # -------------------------------
        # DATASET CHECK
        # -------------------------------
        dataset_id = signal.get("dataset_id")

        if not isinstance(dataset_id, (str, int)):
            return build_reject("Invalid dataset_id type", trace_id, signal)

        dataset = get_dataset(dataset_id)

        if not isinstance(dataset, dict):
            return build_flag("Dataset not registered", trace_id, signal)

        # -------------------------------
        # DATASET STATUS
        # -------------------------------
        if dataset.get("status") != "active":
            result = {
                "signal_id": signal.get("signal_id"),
                "status": "FLAG",
                "confidence_score": dataset.get("trust_score", 0.5),
                "trace_id": trace_id,
                "reason": "Dataset inactive"
            }

            validate_output_schema(result)
            emit_bucket_artifact(result)
            emit_telemetry(signal, result)

            return result

        # -------------------------------
        # FEATURE VALIDATION
        # -------------------------------
        value = signal.get("value")
        feature = str(signal.get("feature_type", "")).lower()

        if not _is_valid_number(value):
            return build_reject("Invalid value type", trace_id, signal)

        # -------------------------------
        # RULE LOGIC
        # -------------------------------

        if feature == "temperature":
            if value >= 35:
                status = "FLAG"
                confidence = 0.7
                reason = "Temperature anomaly"
            else:
                status = "ALLOW"
                confidence = 0.9
                reason = "Normal temperature"

        elif feature == "aqi":
            if value >= 150:
                status = "FLAG"
                confidence = 0.7
                reason = "AQI anomaly"
            else:
                status = "ALLOW"
                confidence = 0.9
                reason = "Normal AQI"

        elif feature == "traffic":
            if value >= 70:
                status = "FLAG"
                confidence = 0.7
                reason = "Traffic anomaly"
            else:
                status = "ALLOW"
                confidence = 0.9
                reason = "Normal traffic"

        else:
            # ✅ SVACS ACOUSTIC CASE
            status = "ALLOW"
            confidence = float(value)   # dynamic confidence
            reason = "Valid signal"

        # -------------------------------
        # FINAL OUTPUT
        # -------------------------------
        result = {
            "signal_id": signal.get("signal_id"),
            "status": status,   # ONLY ALLOW / FLAG
            "confidence_score": confidence,
            "trace_id": trace_id,
            "reason": reason
        }

        validate_output_schema(result)
        emit_bucket_artifact(result)
        emit_telemetry(signal, result)

        return result

    except Exception as e:
        return build_flag(str(e), None, signal)


# -------------------------------
# VALIDATE BATCH
# -------------------------------
def validate_batch(signals):

    try:
        if not isinstance(signals, list):
            return {
                "status": "FLAG",
                "reason": "Input must be list",
                "trace_id": None
            }

        safe_signals = [s for s in signals if isinstance(s, dict)]
        safe_signals.sort(key=lambda x: str(x.get("signal_id", "")))

        results = [validate_signal(s) for s in safe_signals]

        return {
            "status": "SUCCESS",
            "results": results
        }

    except Exception as e:
        return {
            "status": "FLAG",
            "reason": str(e),
            "trace_id": None
        }


# -------------------------------
# FILTER VALID SIGNALS
# -------------------------------
def get_validated_signals(signals):

    try:
        batch = validate_batch(signals)

        if batch.get("status") == "FLAG":
            return batch

        return [
            r for r in batch.get("results", [])
            if isinstance(r, dict) and r.get("status") in ["ALLOW", "FLAG"]
        ]

    except Exception as e:
        return {
            "status": "FLAG",
            "reason": str(e),
            "trace_id": None
        }
