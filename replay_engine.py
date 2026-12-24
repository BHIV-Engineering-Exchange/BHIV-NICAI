import json
import os
from datetime import datetime, timezone

LOG_FILES = [
    "logs/ingestion_logs.json",
    "logs/tantra_logs.json",
    "logs/validation_logs.json",
    "logs/anomaly_logs.json",
    "logs/pattern_logs.json",
    "logs/contract_logs.json",
    "logs/action_logs.json",
    "logs/ttg_logs.json"
]
REQUIRED_STAGES = [
    "INGESTION",
    "TANTRA_PARTICIPATION",
    "VALIDATION",
    "ANALYSIS",
    "CLUSTER_ANALYSIS",
    "CONTRACT_VALIDATION",
    "ACTION",
    "TTG_CONSUME"
]


def record_trace_stage(filename, log_type, trace_id, sequence_id, data):
    """Append an ordered trace stage entry to logs/<filename> for read-only replay."""
    if not trace_id:
        return
    try:
        os.makedirs("logs", exist_ok=True)
        entry = {
            "trace_id": str(trace_id),
            "sequence_id": sequence_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": log_type,
            "data": data,
        }
        with open(f"logs/{filename}", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception as e:
        print("TRACE LOG ERROR:", filename, str(e))


def load_logs(filepath):
    """
    Load replay logs from either:
    1. JSON array format (legacy)
    2. JSONL (JSON Lines) format (current runtime)
    """

    if not os.path.exists(filepath):
        return []

    try:
        with open(filepath, "r", encoding="utf-8") as f:

            content = f.read().strip()

            if not content:
                return []

            # -----------------------------
            # Legacy JSON array support
            # -----------------------------
            if content.startswith("["):
                data = json.loads(content)

                if isinstance(data, list):
                    return data

                return [data]

            # -----------------------------
            # JSONL support
            # -----------------------------
            records = []

            for line in content.splitlines():

                line = line.strip()

                if not line:
                    continue

                try:
                    records.append(json.loads(line))

                except json.JSONDecodeError as e:
                    print(
                        f"JSONL PARSE WARNING: {filepath}: {e}"
                    )

            return records

    except Exception as e:

        print("LOAD ERROR:", filepath, str(e))

        return []
    
def find_trace_entries(trace_id):
    collected = []
    for filepath in LOG_FILES:
        logs = load_logs(filepath)
        for entry in logs:
            entry_trace = (
                entry.get("trace_id")
                or entry.get("data", {}).get("trace_id")
            )
            if entry_trace == trace_id:
                collected.append(entry)

    # Immutable order reconstruction by sequence_id then timestamp
    collected.sort(
        key=lambda x: (
            x.get("sequence_id") if x.get("sequence_id") is not None else 999999,
            str(x.get("timestamp", "")),
        )
    )
    return collected


def verify_replay(trace_id):
    """Strictly read-only trace replay verification. Never executes external actions."""
    entries = find_trace_entries(trace_id)
    sequence_ids = [
        entry.get("sequence_id")
        for entry in entries
        if entry.get("sequence_id") is not None
    ]

    ordered_correctly = sequence_ids == sorted(sequence_ids)
    found_stages = [entry.get("type") for entry in entries if entry.get("type")]
    missing = [stage for stage in REQUIRED_STAGES if stage not in found_stages]

    if not entries:
        replay_status = "NOT_FOUND"
    elif not missing:
        replay_status = "COMPLETE"
    else:
        replay_status = "PARTIAL"

    return {
        "trace_id": trace_id,
        "read_only": True,
        "entries_count": len(entries),
        "found_stages": found_stages,
        "missing_stages": missing,
        "ordered_replay": ordered_correctly,
        "sequence_chain": sequence_ids,
        "replay_status": replay_status,
    }

if __name__ == "__main__":

    test_trace = input("Enter trace_id: ")

    replay_entries = find_trace_entries(test_trace)

    print("\nREPLAY ENTRIES\n")
    print(json.dumps(replay_entries, indent=2))

    summary = verify_replay(test_trace)

    print("\nREPLAY SUMMARY\n")
    print(json.dumps(summary, indent=2))