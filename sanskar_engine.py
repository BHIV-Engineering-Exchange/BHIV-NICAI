import uuid

# OPTIONAL SAFE IMPORT

try:
    from bucket_emitter import emit_bucket_artifact
except ImportError:
    def emit_bucket_artifact(x):
        pass


RISK_ANOMALY_BAND = {
    "LOW": 0.2,
    "MEDIUM": 0.6,
    "HIGH": 0.9,
}


# -----------------------------------
# RISK LEVEL ENGINE
# -----------------------------------

def get_risk_level(value):

    try:
        value = float(value)
    except:
        value = 0.0

    # Weather / AQI dataset thresholds
    if value >= 45:
        return "HIGH"

    elif value >= 35:
        return "MEDIUM"

    else:
        return "LOW"


# -----------------------------------
# ANOMALY DETECTOR
# -----------------------------------

def detect_anomaly(signal):

    metadata = signal.get("metadata", {})

    if metadata.get("anomaly_flag") is True:
        return True

    return False


# -----------------------------------
# EXPLANATION ENGINE
# -----------------------------------

def generate_explanation(value, feature_type, risk, anomaly):

    if anomaly:
        return f"Anomalous {feature_type} signal detected"

    if risk == "HIGH":
        return f"High {feature_type} reading detected"

    if risk == "MEDIUM":
        return f"Moderate {feature_type} reading detected"

    return f"Normal {feature_type} reading detected"


# -----------------------------------
# MAIN ANALYSIS ENGINE
# -----------------------------------

def analyze_signal(signal):

    trace_id = (
        signal.get("trace_id")
        if isinstance(signal, dict) and isinstance(signal.get("trace_id"), str) and signal.get("trace_id").strip()
        else f"TRACE_{uuid.uuid4().hex[:12]}"
    )

    try:
        value = float(signal.get("value", 0))

        feature_type = signal.get(
            "feature_type",
            "unknown_feature"
        )

        anomaly = detect_anomaly(signal)

        risk = get_risk_level(value)

        if anomaly:
            risk = "HIGH"

        explanation = generate_explanation(
            value,
            feature_type,
            risk,
            anomaly
        )

        # D5: Preserve raw_value separately and expose bounded 0.0-1.0 rule-band scores
        # (never divide raw temperature/AQI readings by an arbitrary constant).
        if str(feature_type).lower() == "acoustic" and 0.0 <= value <= 1.0:
            confidence = round(value, 4)
            anomaly_score = 1.0 if anomaly else round(1.0 - value, 4)
            scoring_mode = "acoustic_probability"
        else:
            confidence = 0.85
            anomaly_score = RISK_ANOMALY_BAND.get(risk, 0.2)
            scoring_mode = "rule_band_v1"

        intelligence = {
            "trace_id": trace_id,
            "feature_type": feature_type,
            "raw_value": value,
            "confidence": confidence,
            "risk_level": risk,
            "anomaly_flag": anomaly,
            "anomaly_score": anomaly_score,
            "scoring_mode": scoring_mode,
            "anomaly_type": feature_type,
            "recommendation_signal": risk,
            "explanation": explanation
        }

        emit_bucket_artifact({
            "trace_id": trace_id,
            "input": signal,
            "output": intelligence,
            "layer": "SANSKAR_ENGINE"
        })

        return intelligence

    except Exception as e:

        return {
            "trace_id": trace_id,
            "status": "ERROR",
            "reason": str(e)
        }


# -----------------------------------
# PATTERN DETECTION
# -----------------------------------

def analyze_patterns(events):

    try:

        if not events:
            return {
                "pattern_id": "PATTERN_000",
                "anomaly_count": 0,
                "affected_zones": [],
                "pattern_type": "NONE",
                "severity_trend": "STABLE",
                "pattern_summary": "No events received"
            }

        anomaly_count = len([
            e for e in events
            if e.get("risk_level") in ["HIGH", "MEDIUM"]
        ])

        return {
            "pattern_id": "PATTERN_001",
            "anomaly_count": anomaly_count,
            "affected_zones": [],
            "pattern_type": "ENVIRONMENTAL_CLUSTER",
            "severity_trend": "STABLE",
            "pattern_summary": f"{anomaly_count} elevated-risk events detected"
        }

    except Exception as e:

        return {
            "status": "ERROR",
            "reason": str(e)
        }
