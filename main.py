from integration_orchestrator import orchestrate_intelligence
from cluster_intelligence import analyze_signal_cluster
from contract_validator import validate_contract
from action_router import route_action
from tantra_participation import emit_tantra_participation
from ttg_simulation import emit_ttg_consume
from replay_engine import record_trace_stage, verify_replay

from fastapi import FastAPI, Body
from fastapi.responses import HTMLResponse, JSONResponse
from datetime import datetime, timezone
import json
import os
import traceback

from validator import validate_signal
from samachar_input_adapter import load_data, convert_to_signals
from sanskar_engine import analyze_signal, analyze_patterns
from error_handler import error_response
from fastapi.middleware.cors import CORSMiddleware
from v1_routes import get_readiness_status, v1_router

app = FastAPI()

app.include_router(v1_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
os.makedirs("logs", exist_ok=True)

# -----------------------------
# SAFE HELPERS
# -----------------------------
def to_str(v):
    try:
        return str(v)
    except:
        return "N/A"


def to_float(v):
    try:
        return float(v)
    except:
        return 0.0


# -----------------------------
# LOGGING
# -----------------------------
def log_data(filename, log_type, data):
    try:
        with open(f"logs/{filename}", "a") as f:
            f.write(json.dumps({
                "trace_id": to_str(data.get("trace_id")),
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "type": log_type,
                "data": data
            }, default=str) + "\n")
    except:
        pass


# -----------------------------
# ROOT
# -----------------------------
@app.get("/", response_class=HTMLResponse)
def home():
    return """
    <html>
        <body>
            <h2>NICAI Running ✅</h2>
            <a href="/dashboard">Open Dashboard</a>
        </body>
    </html>
    """

# -----------------------------
# HEALTH CHECK
# -----------------------------
@app.get("/health")
def health():
    """
    Health check endpoint for deployment,
    monitoring and integration.
    """
    return {
        "status": "healthy",
        "service": "NICAI Intelligence Engine",
        "version": "1.0.0",
        "timestamp": datetime.now(timezone.utc).isoformat()
    }


@app.get("/ready")
def ready():
    """
    Readiness endpoint reporting dependency & DATA-01 availability separately from /health.
    """
    return get_readiness_status()

# -----------------------------
# REPLAY TRACE VERIFICATION
# -----------------------------
@app.get("/trace/{trace_id}")
def replay_trace(trace_id: str):
    """
    Strictly read-only replay verification endpoint.
    Returns replay summary for a given trace ID, or 404 when not found.
    """
    try:
        cleaned_id = (trace_id or "").strip()
        if not cleaned_id:
            return JSONResponse(
                status_code=400,
                content={"status": "ERROR", "trace_id": trace_id, "reason": "Missing trace_id"},
            )
        result = verify_replay(cleaned_id)
        if result.get("replay_status") == "NOT_FOUND":
            return JSONResponse(status_code=404, content=result)
        return result

    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"status": "ERROR", "trace_id": trace_id, "reason": str(e)},
        )

# =========================================================
# 🔥 FIXED PIPELINE API (ONLY THIS PART CHANGED)
# =========================================================
@app.post("/nicai/evaluate")
def evaluate(signals: list = Body(...)):

    try:
        if not isinstance(signals, list):
            return error_response("Input must be list")

        results = []
        processed = []

        for signal in signals:

            if not isinstance(signal, dict):
                continue

            # ---------------- VALIDATION ----------------
            validation = validate_signal(signal)
            trace_id = validation.get("trace_id")
            record_trace_stage("validation_logs.json", "VALIDATION", trace_id, 1, validation)

            if validation.get("status") == "REJECT":
                results.append(validation)
                continue

            signal["trace_id"] = trace_id

            # ---------------- FIX: DEFINE ANALYSIS ----------------
            try:
                analysis = analyze_signal(signal)
            except Exception:
                analysis = {
                    "trace_id": trace_id,
                    "risk_level": "LOW",
                    "anomaly_score": 0.0,
                    "confidence": 0.0,
                    "anomaly_type": "UNKNOWN",
                    "explanation": "fallback analysis"
                }

            record_trace_stage("anomaly_logs.json", "ANALYSIS", trace_id, 2, analysis)

            combined = {
                "signal_id": signal.get("signal_id"),
                "trace_id": trace_id,
                "validation": validation,
                "analysis": analysis
            }

            results.append(combined)

            processed.append({
                "trace_id": trace_id,
                "risk_level": analysis.get("risk_level", "LOW"),
                "latitude": signal.get("latitude"),
                "longitude": signal.get("longitude")
            })

        pattern = analyze_patterns(processed)
        for item in processed:
            record_trace_stage("pattern_logs.json", "PATTERN", item.get("trace_id"), 3, pattern)

        if not results or not processed:
            overall_status = "REJECTED"
        elif len(processed) < len(results):
            overall_status = "PARTIAL"
        else:
            overall_status = "SUCCESS"

        return {
            "status": overall_status,
            "results": results,
            "pattern": pattern
        }

    except Exception as e:
        traceback.print_exc()
        return error_response(str(e))


# =========================================================
# DASHBOARD (UNCHANGED - EXACT SAME AS YOUR ORIGINAL)
# =========================================================
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():

    try:
        weather, aqi = load_data()

        if weather is None or aqi is None:
            return HTMLResponse("<h3>Error: Dataset not loaded</h3>")

        signals = convert_to_signals(weather, aqi)

        if not isinstance(signals, list) or not signals:
            return HTMLResponse("<h3>No data available</h3>")

        rows = ""
        processed_outputs = []

        for signal in signals[:20]:

            if not isinstance(signal, dict):
                continue

            # VALIDATION
            validation = validate_signal(signal)

            if not isinstance(validation, dict):
                continue

            if validation.get("status") == "REJECT":
                continue

            validation_status = validation.get("status")
            trace_id = to_str(validation.get("trace_id"))

            # ANALYSIS
            analysis = analyze_signal(signal)

            if not isinstance(analysis, dict):
                continue

            risk = str(analysis.get("risk_level", "LOW"))
            confidence = analysis.get("confidence", 0)

            # ACTION
            if risk == "HIGH":
                step = "Escalation recommended"
                action_label = "Escalate"
                action_type = "eligible_for_escalation"
                row_color = "#ffe6e6"

            elif risk == "MEDIUM":
                step = "Needs review"
                action_label = "Review"
                action_type = "requires_review"
                row_color = "#fff5cc"

            else:
                step = "Monitor"
                action_label = "Monitor"
                action_type = "monitor"
                row_color = ""

            processed_outputs.append({
                "signal_id": to_str(signal.get("signal_id")),
                "trace_id": trace_id,
                "risk_level": risk,
                "latitude": to_float(signal.get("latitude")),
                "longitude": to_float(signal.get("longitude")),
                "anomaly_score": float(analysis.get("anomaly_score", 0))
            })

            log_data("validation_logs.json", "VALIDATION", validation)
            log_data("anomaly_logs.json", "ANALYSIS", analysis)

            rows += f"""
            <tr style="background-color:{row_color};">
                <td>{to_str(signal.get("signal_id"))}</td>
                <td>{trace_id}</td>
                <td>{validation_status}</td>
                <td>{risk}</td>
                <td>{confidence}</td>
                <td>{to_str(analysis.get("anomaly_type"))}</td>
                <td>{to_str(analysis.get("explanation"))}</td>
                <td>{step}</td>
                <td>
                    <button onclick="sendAction('{trace_id}','{action_type}','{risk}')">
                        {action_label}
                    </button>
                </td>
            </tr>
            """

        pattern = analyze_patterns(processed_outputs)
        log_data("pattern_logs.json", "PATTERN", pattern)

        total_signals = len(signals)
        total_anomalies = len([o for o in processed_outputs if o.get("risk_level") != "LOW"])

        try:
            with open("logs/action_logs.json") as f:
                action_count = len(f.readlines())
        except:
            action_count = 0

        return HTMLResponse(f"""
        <html>
        <body>
            <h2>NICAI Dashboard</h2>

            <p>Total Signals: {total_signals}</p>
            <p>Total Anomalies: {total_anomalies}</p>
            <p>Actions Logged: {action_count}</p>

            <h3>Pattern Summary</h3>
            <p>{pattern}</p>

            <table border="1" cellpadding="5">
                <tr>
                    <th>ID</th>
                    <th>Trace ID</th>
                    <th>Validation</th>
                    <th>Risk</th>
                    <th>Confidence</th>
                    <th>Type</th>
                    <th>Explanation</th>
                    <th>Step</th>
                    <th>Action</th>
                </tr>
                {rows}
            </table>

        </body>
        </html>
        """)

    except Exception as e:
        traceback.print_exc()
        return HTMLResponse(f"<h3>Error: {str(e)}</h3>")


# -----------------------------
# ACTION ROUTER (UNCHANGED)
# -----------------------------
@app.post("/action")
def trigger_action(data: dict):

    try:
        if not isinstance(data, dict):
            return JSONResponse(status_code=400, content=error_response("Invalid input"))

        if not str(data.get("trace_id") or "").strip() or not str(data.get("action_type") or "").strip():
            return JSONResponse(
                status_code=400,
                content=error_response("trace_id and action_type are required"),
            )

        risk = data.get("risk_level", "LOW")

        if risk == "HIGH":
            target = "authority"
        elif risk == "MEDIUM":
            target = "operator"
        else:
            target = "system"

        action_payload = {
            "trace_id": to_str(data.get("trace_id")),
            "action_type": data.get("action_type"),
            "target_role": target,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "context": {}
        }

        log_data("action_logs.json", "ACTION", action_payload)

        return {
            "status": "SUCCESS",
            "action": action_payload
        }

    except Exception as e:
        return error_response(str(e))
    

# -----------------------------
# CONTRACT VALIDATION
# -----------------------------
@app.post("/contract/validate")
def validate_output_contract(payload: dict = Body(...)):
    """
    Validate NICAI intelligence output contract.
    """
    try:
        result = validate_contract(payload)
        return result

    except Exception as e:
        return {
            "contract_status": "ERROR",
            "errors": [str(e)]
        }
    

# -----------------------------
# CLUSTER ANALYSIS
# -----------------------------
@app.post("/cluster/analyze")
def cluster_analysis(processed: list = Body(...)):
    """
    Perform multi-signal cluster intelligence analysis.
    """
    try:
        if not isinstance(processed, list):
            return {
                "status": "ERROR",
                "reason": "Input must be a list of processed intelligence outputs."
            }

        result = analyze_signal_cluster(processed)
        return result

    except Exception as e:
        return {
            "status": "ERROR",
            "reason": str(e)
        }

@app.get("/run")
def run_pipeline():

    signal = {
        "signal_id": "TASK12_DEMO",
        "trace_id": "TASK12_TRACE",
        "feature_type": "aqi",
        "value": 180,
        "location": "Delhi",
        "status": "ALLOW"
    }

    processed = []

    intelligence = orchestrate_intelligence(signal)
    processed.append(intelligence)

    cluster_result = analyze_signal_cluster(processed)

    contract_result = validate_contract(cluster_result)

    if contract_result["contract_status"] != "VALID":
        return {
            "contract_result": contract_result,
            "status": "BLOCKED"
        }

    action = route_action(cluster_result)

    tantra = emit_tantra_participation(cluster_result)

    ttg = emit_ttg_consume(tantra)

    return {
        "status": "DEMO_ONLY",
        "legacy_demo": True,
        "cluster_result": cluster_result,
        "contract_result": contract_result,
        "action": action,
        "tantra_participation": tantra,
        "ttg_consume": ttg
    }