#!/usr/bin/env python3
"""
CWS NeuroNova - TS2626: Implement a repeatable refresh

IMPORTANT:
- This script supports a manually exported CSV or an embedded simulated sample.
- It does NOT connect to Razorpay APIs.
- Sample values and outputs are clearly marked SIMULATED.
- Do not include donor personal data in input files.
"""

import argparse
import csv
import json
import re
from collections import defaultdict
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"
COLUMNS = [
    "payment_id", "payment_date", "amount", "currency", "status",
    "payment_method", "programme", "campaign_tag", "is_recurring"
]
PERSONAL_DATA_COLUMNS = {
    "name", "full_name", "email", "phone", "address", "pan",
    "card_number", "upi_id", "donor_name", "donor_email", "donor_phone"
}
VALID_STATUSES = {"captured", "refunded", "failed"}
VALID_METHODS = {"card", "netbanking", "upi", "wallet", "other"}

# Embedded test rows are invented and must never be represented as live platform data.
SIMULATED_ROWS = [
    ["pay_SIM000001", "2026-11-01", "2500.00", "INR", "captured", "card", "Wildlife", "Giving-Tuesday", "false"],
    ["pay_SIM000002", "2026-11-02", "300.00", "INR", "captured", "upi", "General", "monthly-circle", "true"],
    ["pay_SIM000003", "2026-11-03", "5000.00", "INR", "captured", "netbanking", "Wildlife", "Giving-Tuesday", "false"],
    ["pay_SIM000004", "2026-11-04", "750.00", "INR", "captured", "wallet", "General", "newsletter-nov", "false"],
    ["pay_SIM000005", "2026-11-05", "1500.00", "INR", "refunded", "upi", "General", "year-end", "false"],
    ["pay_SIM000006", "2026-11-06", "400.00", "INR", "failed", "card", "General", "", "false"],
    ["pay_SIM000007", "2026-11-07", "1200.00", "INR", "captured", "upi", "Wildlife", "year-end", "false"],
    ["pay_SIM000008", "2026-11-08", "900.00", "INR", "captured", "upi", "General", "monthly-circle", "true"],
]


def now_ist():
    return datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds")


def truthy(value):
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def read_input(input_path):
    """Return rows, source label, and whether the input is simulated."""
    if input_path is None:
        return [dict(zip(COLUMNS, row)) for row in SIMULATED_ROWS], \
               "SIMULATED EMBEDDED SAMPLE", True

    input_path = Path(input_path)
    if not input_path.exists():
        raise FileNotFoundError(f"Input CSV not found: {input_path}")

    with input_path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        headers = {str(h or "").strip().lower() for h in (reader.fieldnames or [])}

        found_personal = headers.intersection(PERSONAL_DATA_COLUMNS)
        if found_personal:
            raise ValueError(
                "Input rejected because personal-data columns are present: "
                + ", ".join(sorted(found_personal))
            )

        missing = set(COLUMNS) - headers
        if missing:
            raise ValueError("Required columns missing: " + ", ".join(sorted(missing)))

        # Normalize header case/spacing into the agreed column names.
        normalized_rows = []
        for row in reader:
            normalized_rows.append({
                canonical: next(
                    (str(value or "").strip() for key, value in row.items()
                     if str(key or "").strip().lower() == canonical),
                    ""
                )
                for canonical in COLUMNS
            })

    simulated = "SIMULATED" in input_path.name.upper()
    source_label = f"{'SIMULATED ' if simulated else 'MANUAL CSV EXPORT '}{input_path.name}"
    return normalized_rows, source_label, simulated


def validate_and_clean(rows):
    accepted = []
    rejected = []
    warnings = []
    seen_ids = set()
    today = datetime.now(ZoneInfo("Asia/Kolkata")).date()

    for line_number, row in enumerate(rows, start=2):
        payment_id = row.get("payment_id", "").strip()
        reason = None

        if not payment_id:
            reason = "missing payment_id"
        elif payment_id in seen_ids:
            reason = "duplicate payment_id in input file"
        else:
            seen_ids.add(payment_id)

        try:
            parsed_date = date.fromisoformat(row.get("payment_date", "").strip())
            if parsed_date > today:
                reason = reason or "payment_date is in the future"
        except ValueError:
            parsed_date = None
            reason = reason or "payment_date must be YYYY-MM-DD"

        amount_text = row.get("amount", "").strip()
        try:
            amount = Decimal(amount_text)
            if not amount.is_finite() or amount <= 0:
                reason = reason or "amount must be a positive number"
            if amount.as_tuple().exponent < -2:
                reason = reason or "amount must have max 2 decimals"
        except (InvalidOperation, ValueError):
            amount = None
            reason = reason or "amount is not a valid number"

        currency = row.get("currency", "").strip().upper()
        if currency != "INR":
            reason = reason or "currency is not INR"

        status = row.get("status", "").strip().lower()
        if status not in VALID_STATUSES:
            reason = reason or f"unknown status '{status}'"

        method = row.get("payment_method", "").strip().lower()
        if method not in VALID_METHODS:
            method = "other"
            warnings.append(f"Line {line_number}: payment_method mapped to other")

        programme = row.get("programme", "").strip()
        if not programme:
            programme = "General"
            warnings.append(f"Line {line_number}: blank programme mapped to General")

        campaign_tag = row.get("campaign_tag", "").strip().lower()
        if not campaign_tag:
            campaign_tag = "untagged"

        recurring = truthy(row.get("is_recurring", "false"))

        if reason:
            rejected.append({
                "line": line_number,
                "payment_id": payment_id,
                "reason": reason
            })
            continue

        accepted.append({
            "payment_id": payment_id,
            "payment_date": parsed_date.isoformat(),
            "amount": f"{amount:.2f}",
            "currency": currency,
            "status": status,
            "payment_method": method,
            "programme": programme,
            "campaign_tag": campaign_tag,
            "is_recurring": str(recurring).lower()
        })

    return accepted, rejected, warnings


def upsert_records(accepted, clean_file):
    """Merge by payment_id; update existing rows, insert new ones."""
    existing = {}
    if clean_file.exists():
        with clean_file.open("r", newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("payment_id"):
                    existing[row["payment_id"]] = row

    new_count = 0
    for row in accepted:
        if row["payment_id"] not in existing:
            new_count += 1
        existing[row["payment_id"]] = row

    clean_file.parent.mkdir(parents=True, exist_ok=True)
    with clean_file.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=COLUMNS)
        writer.writeheader()
        for key in sorted(existing):
            writer.writerow(existing[key])

    return new_count, len(existing), list(existing.values())


def build_metrics(records, source, refresh_time, data_status):
    """Captured payments are counted as donations; refunded amounts are reported separately."""
    captured = [r for r in records if r["status"] == "captured"]
    refunded = [r for r in records if r["status"] == "refunded"]
    metrics = []

    def add_metric(dimension, value, subset):
        total = sum((Decimal(r["amount"]) for r in subset), Decimal("0.00"))
        count = len(subset)
        average = (total / count) if count else Decimal("0.00")
        metrics.append({
            "dimension": dimension,
            "value": value,
            "total_amount_inr": f"{total:.2f}",
            "donation_count": count,
            "avg_donation_inr": f"{average:.2f}",
            "source": source,
            "refreshed_at": refresh_time,
            "data_status": data_status
        })

    add_metric("overall", "all", captured)
    for dimension, field in [("campaign_tag", "campaign_tag"),
                             ("payment_method", "payment_method")]:
        values = sorted({r[field] for r in captured})
        for value in values:
            add_metric(dimension, value, [r for r in captured if r[field] == value])

    add_metric("refunded reported separately", "all", refunded)
    return metrics


def write_csv(path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(
        description="CWS TS2626 repeatable refresh (manual CSV or simulated sample)"
    )
    parser.add_argument(
        "input_csv", nargs="?",
        help="CSV input file. If omitted, uses clearly labelled embedded simulated data."
    )
    args = parser.parse_args()

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    refresh_time = now_ist()

    try:
        rows, source, simulated = read_input(args.input_csv)
        accepted, rejected, warnings = validate_and_clean(rows)
        clean_file = OUTPUT_DIR / "clean_payments.csv"
        new_count, total_count, stored_records = upsert_records(accepted, clean_file)

        data_status = "SIMULATED" if simulated else "MANUAL CSV EXPORT - NOT API LIVE"
        metrics = build_metrics(stored_records, source, refresh_time, data_status)

        write_csv(
            OUTPUT_DIR / "metrics_summary.csv",
            metrics,
            ["dimension", "value", "total_amount_inr", "donation_count",
             "avg_donation_inr", "source", "refreshed_at", "data_status"]
        )
        write_csv(
            OUTPUT_DIR / "rejected_rows.csv",
            rejected,
            ["line", "payment_id", "reason"]
        )

        log = {
            "source": source,
            "refresh_time": refresh_time,
            "data_status": data_status,
            "rows_read": len(rows),
            "rows_accepted": len(accepted),
            "rows_rejected": len(rejected),
            "new_rows_added": new_count,
            "total_rows_stored": total_count,
            "warnings": warnings,
            "note": "No live Razorpay API connection is performed by this script."
        }
        (OUTPUT_DIR / "refresh_log.json").write_text(
            json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        print("Refresh completed.")
        print(f"Source: {source}")
        print(f"Refresh time (IST): {refresh_time}")
        print(f"Data status: {data_status}")
        print(f"Rows read: {len(rows)} | accepted: {len(accepted)} | rejected: {len(rejected)}")
        print(f"New rows added: {new_count} | total rows stored: {total_count}")
        print(f"Outputs saved in: {OUTPUT_DIR}")
        print("Run again with the same input to repeat the refresh.")
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
