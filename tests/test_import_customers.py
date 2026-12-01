from __future__ import annotations

import inspect
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.customer import details_from_record
from assistant.import_customers import (
    ImportSummary,
    excel_rows,
    import_excel_customers,
    prompt_excel_import,
)
from assistant.phone import parse_phone, region_hint_from_filename


def _write_xlsx(path: Path, rows: list[list[object]]) -> None:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    for index, row in enumerate(rows, start=1):
        for column, value in enumerate(row, start=1):
            sheet.cell(index, column, value)
    book.save(path)


class _Cursor:
    def __init__(
        self,
        customers: list[tuple] | None = None,
        ghost_count: int = 3,
    ) -> None:
        self.customers = list(customers or [])
        self.ghost_count = ghost_count
        self.updated: list[list[object]] = []
        self.deleted = False
        self.sql: list[str] = []
        self._rows: list = []

    def execute(self, sql: str, params=None):
        self.sql.append(sql)
        text = sql.lower()
        if "select count(*)" in text:
            self._rows = [(self.ghost_count,)]
        elif text.strip().startswith("delete"):
            self.deleted = True
            if "customerid in" not in text:
                self.ghost_count = 0
            self._rows = []
        elif "select customerid" in text:
            self._rows = list(self.customers)
        elif text.strip().startswith("update"):
            self.updated.append(list(params) if params is not None else [])
            self._rows = []
        else:
            self._rows = []
        return self

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class _Connection:
    def __init__(self, cursor: _Cursor) -> None:
        self._cursor = cursor
        self.committed = False
        self.closed = False

    def cursor(self):
        return self._cursor

    def commit(self) -> None:
        self.committed = True

    def close(self) -> None:
        self.closed = True


def _run_import(folder: Path, cursor: _Cursor) -> ImportSummary:
    connection = _Connection(cursor)
    with patch(
        "assistant.import_customers.open_sql",
        return_value=(
            connection,
            {"table": "dimcustomer", "fact_table": "FactLogin"},
            {"password": "secret"},
        ),
    ):
        summary = import_excel_customers(folder)
    return summary, connection


class ImportCustomerTests(unittest.TestCase):
    def test_parse_algeria_numbers_to_e164(self) -> None:
        for raw in ("213655814408", "+213655814408", "00213655814408"):
            parsed = parse_phone(raw)
            self.assertIsNotNone(parsed, raw)
            assert parsed is not None
            self.assertEqual(parsed.e164, "+213655814408")
            self.assertEqual(parsed.country, "Algeria")
            self.assertEqual(parsed.calling_code, "213")
            self.assertEqual(parsed.digit_key, "213655814408")

    def test_invalid_number_is_rejected(self) -> None:
        self.assertIsNone(parse_phone("12345"))
        self.assertIsNone(parse_phone("0000000000"))
        self.assertIsNone(parse_phone(""))

    def test_national_number_uses_filename_country(self) -> None:
        region = region_hint_from_filename("Algeria_TikTok.xlsx")
        self.assertEqual(region, "DZ")
        parsed = parse_phone("0655814408", region)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.e164, "+213655814408")
        self.assertEqual(parsed.country, "Algeria")

    def test_headerless_excel_reads_column_a(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "Algeria_TikTok.xlsx"
            _write_xlsx(path, [["213655814408"], ["213559270915"]])
            rows = excel_rows(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["PhoneNumber"], "213655814408")
        self.assertEqual(rows[0]["region_hint"], "DZ")

    def test_header_excel_maps_phone_column(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "phones.xlsx"
            _write_xlsx(
                path,
                [
                    ["PhoneNumber", "Country"],
                    ["213655814408", "Algeria"],
                    ["", "Algeria"],
                ],
            )
            rows = excel_rows(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["PhoneNumber"], "213655814408")

    def test_import_updates_existing_and_skips_duplicates(self) -> None:
        cursor = _Cursor(
            customers=[
                (1, "Algeria", "+213655814408"),
                (2, "Algeria", None),
            ],
            ghost_count=4,
        )
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            _write_xlsx(
                folder / "Algeria_TikTok.xlsx",
                [["213655814408"], ["not-a-phone"], ["213559270915"]],
            )
            summary, connection = _run_import(folder, cursor)
        self.assertTrue(cursor.deleted)
        self.assertEqual(summary.deleted, 4)
        self.assertEqual(summary.updated, 1)
        self.assertEqual(summary.skipped_duplicate, 1)
        self.assertEqual(summary.skipped_invalid, 1)
        self.assertTrue(connection.committed)
        self.assertEqual(cursor.updated[0], ["+213559270915", 2])
        joined = " ".join(cursor.sql).lower()
        self.assertIn("update", joined)
        self.assertIn("phonenumber is null", joined)
        self.assertNotIn("insert into", joined)
        self.assertNotIn("213655814408", summary.status_line())
        self.assertNotIn("+213559270915", summary.status_line())

    def test_import_fills_null_phones_from_every_excel_file(self) -> None:
        cursor = _Cursor(
            customers=[
                (1, "Algeria", "+213655814408"),
                (2, "Algeria", None),
                (3, "Algeria", ""),
            ],
            ghost_count=0,
        )
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            _write_xlsx(folder / "Algeria_a.xlsx", [["213559270915"]])
            _write_xlsx(folder / "Algeria_b.xlsx", [["213555504207"]])
            summary, _connection = _run_import(folder, cursor)
        self.assertEqual(summary.files, 2)
        self.assertEqual(summary.updated, 2)
        self.assertEqual(
            cursor.updated,
            [["+213559270915", 2], ["+213555504207", 3]],
        )

    def test_import_does_not_overwrite_a_phone_that_is_already_set(self) -> None:
        cursor = _Cursor(
            customers=[(1, "Algeria", "+213655814408")],
            ghost_count=0,
        )
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            _write_xlsx(folder / "Algeria_TikTok.xlsx", [["213559270915"]])
            summary, _connection = _run_import(folder, cursor)
        self.assertEqual(summary.updated, 0)
        self.assertEqual(summary.skipped_no_customer, 1)
        self.assertEqual(cursor.updated, [])

    def test_import_does_not_insert_when_no_customer_remains(self) -> None:
        cursor = _Cursor(customers=[], ghost_count=2)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            _write_xlsx(folder / "Algeria_TikTok.xlsx", [["213559270915"]])
            summary, _connection = _run_import(folder, cursor)
        self.assertEqual(summary.updated, 0)
        self.assertEqual(summary.skipped_no_customer, 1)
        self.assertEqual(cursor.updated, [])
        self.assertTrue(cursor.deleted)

    def test_import_source_has_no_insert(self) -> None:
        from assistant import import_customers

        source = inspect.getsource(import_customers)
        self.assertNotIn("INSERT INTO", source)
        self.assertIn("UPDATE", source)
        self.assertIn("delete_imported_customers", source)

    def test_prompt_excel_import_skips_on_no(self) -> None:
        with patch("assistant.import_customers.import_excel_customers") as importer:
            self.assertIsNone(prompt_excel_import(lambda _prompt: "n"))
            self.assertIsNone(prompt_excel_import(lambda _prompt: ""))
            importer.assert_not_called()

    def test_prompt_excel_import_runs_on_yes(self) -> None:
        result = ImportSummary(updated=2)
        with patch(
            "assistant.import_customers.import_excel_customers",
            return_value=result,
        ) as importer:
            summary = prompt_excel_import(lambda _prompt: "yes")
        self.assertEqual(summary, result)
        importer.assert_called_once()

    def test_details_from_record_uses_e164_when_country_unknown(self) -> None:
        details = details_from_record(
            {
                "CustomerId": 9,
                "FullName": "Test",
                "Gender": "",
                "Birthdate": "1992-03-15",
                "Country": "Unknownland",
                "PhoneNumber": "+213655814408",
            }
        )
        self.assertEqual(details.calling_code, "213")
        self.assertEqual(details.national_number, "655814408")
        self.assertEqual(details.full_phone, "+213655814408")

    def test_empty_import_folder_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            summary = import_excel_customers(Path(temp))
        self.assertEqual(summary.updated, 0)
        self.assertIn("No Excel files were found", summary.status_line())


if __name__ == "__main__":
    unittest.main()
