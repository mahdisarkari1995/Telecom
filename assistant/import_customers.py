"""Update DimCustomer phone numbers from Excel. Do not insert new customers."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from assistant.customer import UserDeclined
from assistant.database import open_sql, require_identifier, safe_sql_error
from assistant.phone import (
    cell_text,
    digit_key,
    looks_like_phone,
    parse_phone,
    region_for_country_name,
    region_hint_from_filename,
)
from assistant.reporting import PROJECT_ROOT, mask_text

IMPORT_DIR = PROJECT_ROOT / "Import"
PHONE_HEADERS = ("phone", "phonenumber", "mobile", "tel", "telephone")
FIRST_HEADERS = ("firstname", "first")
LAST_HEADERS = ("lastname", "last")
FULL_HEADERS = ("fullname", "name")
GENDER_HEADERS = ("gender", "sex")
BIRTH_HEADERS = ("birthdate", "birthday", "dob")
COUNTRY_HEADERS = ("country",)
ID_HEADERS = ("customerid", "id")


@dataclass
class ImportSummary:
    files: int = 0
    updated: int = 0
    deleted: int = 0
    skipped_duplicate: int = 0
    skipped_invalid: int = 0
    skipped_no_customer: int = 0
    skipped_xls: int = 0

    def status_line(self) -> str:
        if self.files == 0 and self.skipped_xls == 0 and self.deleted == 0:
            return "No Excel files were found in Import."
        parts = [
            f"Deleted {self.deleted} imported customer rows.",
            f"Updated {self.updated} phone numbers in DimCustomer.",
            f"Skipped {self.skipped_duplicate} duplicates and {self.skipped_invalid} invalid numbers.",
        ]
        if self.skipped_no_customer:
            parts.append(
                f"{self.skipped_no_customer} numbers had no customer with an empty phone."
            )
        if self.skipped_xls:
            parts.append(f"Skipped {self.skipped_xls} .xls file(s); use .xlsx.")
        return " ".join(parts)


def prompt_excel_import(input_func=input) -> ImportSummary | None:
    """Ask before Country. Yes updates phones from Excel; no/Enter skips it."""
    answer = input_func("Import new phone numbers from Excel? [y/N]: ").strip().lower()
    if answer not in ("y", "yes"):
        return None
    return import_excel_customers()


def import_excel_customers(folder: Path | None = None) -> ImportSummary:
    directory = folder or IMPORT_DIR
    summary = ImportSummary()
    if not directory.is_dir():
        print(summary.status_line(), flush=True)
        return summary
    xls_files = sorted(path for path in directory.glob("*.xls") if path.suffix.lower() == ".xls")
    summary.skipped_xls = len(xls_files)
    workbooks = sorted(
        path
        for path in directory.glob("*.xlsx")
        if path.is_file() and not path.name.startswith("~$")
    )
    if not workbooks:
        print(summary.status_line(), flush=True)
        return summary
    connection, config, login = open_sql()
    password = str(login["password"])
    try:
        cursor = connection.cursor()
        table = require_identifier(config["table"], "customer table")
        fact_table = require_identifier(config.get("fact_table", "FactLogin"), "fact table")
        summary.deleted = delete_imported_customers(cursor, table, fact_table, password)
        customers = load_customers_for_update(cursor, table, password)
        known = {
            customer["digit_key"]
            for customer in customers
            if customer["digit_key"]
        }
        queues: dict[str, list[int]] = {}
        by_id = {customer["customer_id"]: customer for customer in customers}
        for customer in customers:
            if customer["digit_key"]:
                continue
            queues.setdefault(customer["country"].lower(), []).append(customer["customer_id"])
        for path in workbooks:
            summary.files += 1
            for row in excel_rows(path):
                parsed = parse_phone(row.get("PhoneNumber"), row.get("region_hint"))
                if parsed is None:
                    summary.skipped_invalid += 1
                    continue
                if parsed.digit_key in known:
                    summary.skipped_duplicate += 1
                    continue
                country = cell_text(row.get("Country")) or parsed.country
                customer_id = _row_customer_id(row)
                if customer_id is not None:
                    target = by_id.get(customer_id)
                    if target is None or target["digit_key"]:
                        summary.skipped_no_customer += 1
                        continue
                    queue = queues.get(target["country"].lower(), [])
                    if customer_id in queue:
                        queue.remove(customer_id)
                else:
                    queue = queues.get(country.lower(), [])
                    customer_id = queue.pop(0) if queue else None
                if customer_id is None or customer_id not in by_id:
                    summary.skipped_no_customer += 1
                    continue
                target = by_id[customer_id]
                if target["digit_key"]:
                    summary.skipped_no_customer += 1
                    continue
                try:
                    cursor.execute(
                        f"UPDATE {table} SET PhoneNumber = ? WHERE CustomerId = ? "
                        "AND (PhoneNumber IS NULL OR LTRIM(RTRIM(CAST(PhoneNumber AS nvarchar(255)))) = N'')",
                        (parsed.e164, customer_id),
                    )
                except Exception as exc:
                    raise UserDeclined(
                        "Excel import could not update a phone number: "
                        + mask_text(safe_sql_error(exc, password))
                    ) from None
                known.add(parsed.digit_key)
                target["digit_key"] = parsed.digit_key
                target["phone"] = parsed.e164
                summary.updated += 1
        connection.commit()
    finally:
        connection.close()
    print(summary.status_line(), flush=True)
    return summary


def delete_imported_customers(cursor, table: str, fact_table: str, password: str) -> int:
    """Remove Excel-inserted rows that have a phone but no name or birthdate."""
    where = (
        "Birthdate IS NULL "
        "AND (FullName IS NULL OR LTRIM(RTRIM(CAST(FullName AS nvarchar(255)))) = N'') "
        "AND (FirstName IS NULL OR LTRIM(RTRIM(CAST(FirstName AS nvarchar(255)))) = N'') "
        "AND (Lastname IS NULL OR LTRIM(RTRIM(CAST(Lastname AS nvarchar(255)))) = N'') "
        "AND PhoneNumber IS NOT NULL "
        "AND LTRIM(RTRIM(CAST(PhoneNumber AS nvarchar(255)))) <> N''"
    )
    try:
        cursor.execute(
            f"DELETE FROM {fact_table} WHERE CustomerId IN "
            f"(SELECT CustomerId FROM {table} WHERE {where})"
        )
    except Exception:
        pass
    try:
        cursor.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}")
        count_row = cursor.fetchone()
        count = int(count_row[0] or 0) if count_row else 0
        if count:
            cursor.execute(f"DELETE FROM {table} WHERE {where}")
        return count
    except Exception as exc:
        raise UserDeclined(
            "Excel import could not delete inserted customer rows: "
            + mask_text(safe_sql_error(exc, password))
        ) from None


def load_customers_for_update(cursor, table: str, password: str) -> list[dict]:
    try:
        rows = cursor.execute(
            f"SELECT CustomerId, Country, PhoneNumber FROM {table} "
            "ORDER BY CustomerId"
        ).fetchall()
    except Exception as exc:
        raise UserDeclined(
            "Excel import could not read DimCustomer: "
            + mask_text(safe_sql_error(exc, password))
        ) from None
    customers = []
    for row in rows:
        customer_id = int(row[0])
        country = cell_text(row[1])
        parsed = parse_phone(row[2])
        key = parsed.digit_key if parsed is not None else digit_key(cell_text(row[2]))
        customers.append(
            {
                "customer_id": customer_id,
                "country": country,
                "phone": parsed.e164 if parsed is not None else cell_text(row[2]),
                "digit_key": key,
            }
        )
    return customers


def excel_rows(path: Path) -> list[dict[str, object]]:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook.worksheets[0]
        rows = list(sheet.iter_rows(values_only=True))
    finally:
        workbook.close()
    if not rows:
        return []
    hint = region_hint_from_filename(path)
    first = rows[0]
    if first and looks_like_phone(first[0]):
        records = []
        for row in rows:
            if not row:
                continue
            phone = cell_text(row[0])
            if not phone:
                continue
            records.append(
                {
                    "PhoneNumber": phone,
                    "region_hint": hint,
                }
            )
        return records
    mapping = column_mapping(first)
    if "PhoneNumber" not in mapping:
        return []
    records = []
    for row in rows[1:]:
        if not row:
            continue
        record: dict[str, object] = {"region_hint": hint}
        for key, index in mapping.items():
            record[key] = row[index] if index < len(row) else None
        if not cell_text(record.get("PhoneNumber")):
            continue
        country = cell_text(record.get("Country"))
        region = region_for_country_name(country) or hint
        record["region_hint"] = region
        records.append(record)
    return records


def column_mapping(header_row: tuple) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for index, cell in enumerate(header_row or ()):
        label = re_header(cell)
        if not label:
            continue
        if label in PHONE_HEADERS:
            mapping["PhoneNumber"] = index
        elif label in ID_HEADERS:
            mapping["CustomerId"] = index
        elif label in FIRST_HEADERS:
            mapping["FirstName"] = index
        elif label in LAST_HEADERS:
            mapping["Lastname"] = index
        elif label in FULL_HEADERS:
            mapping["FullName"] = index
        elif label in GENDER_HEADERS:
            mapping["Gender"] = index
        elif label in BIRTH_HEADERS:
            mapping["Birthdate"] = index
        elif label in COUNTRY_HEADERS:
            mapping["Country"] = index
    return mapping


def re_header(value: object) -> str:
    return "".join(ch for ch in cell_text(value).lower() if ch.isalnum())


def excel_birthdate(value: object):
    if value is None or cell_text(value) == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    text = cell_text(value)
    if " " in text:
        text = text.split(" ", 1)[0]
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _row_customer_id(row: dict) -> int | None:
    text = cell_text(row.get("CustomerId"))
    if text.isdigit():
        return int(text)
    return None


def main(argv: list[str] | None = None) -> int:
    del argv
    try:
        import_excel_customers()
    except UserDeclined as exc:
        print(str(exc), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
