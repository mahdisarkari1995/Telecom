"""Load eligible customers and write FactLogin rows from SQL Server."""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pyodbc

from assistant.customer import SignupDetails, UserDeclined, details_from_record
from assistant.reporting import PROJECT_ROOT

LOGIN_PATH = PROJECT_ROOT / "database login.md"
CONFIG_PATH = PROJECT_ROOT / "sql_config.json"
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CUSTOMER_COLUMNS = (
    "CustomerId",
    "FirstName",
    "Lastname",
    "FullName",
    "Gender",
    "Birthdate",
    "Country",
    "PhoneNumber",
)


def prompt_customer_id(input_func=input) -> int:
    value = input_func("CustomerId: ").strip()
    if not re.fullmatch(r"\d+", value):
        raise UserDeclined("CustomerId must be a number.")
    return int(value)


def choose_from_list(label: str, options: Sequence[str], input_func=input) -> str:
    names = [item.strip() for item in options if str(item).strip()]
    if not names:
        raise UserDeclined(f"No {label.lower()} values were found.")
    shown = ", ".join(names)
    value = input_func(f"{label} ({shown}): ").strip()
    if not value:
        raise UserDeclined(f"{label} was not chosen.")
    matches = [item for item in names if item.lower() == value.lower()]
    if len(matches) != 1:
        raise UserDeclined(f"Choose one of: {shown}.")
    return matches[0]


def load_customer_by_id(customer_id: int) -> SignupDetails:
    login = read_sql_login(LOGIN_PATH)
    config = read_sql_config(CONFIG_PATH)
    table = require_identifier(config["table"], "customer table")
    query = (
        "SELECT "
        + ", ".join(CUSTOMER_COLUMNS)
        + f" FROM {table} WHERE CustomerId = ?"
    )
    with sql_connection(config, login) as connection:
        try:
            row = connection.cursor().execute(query, customer_id).fetchone()
        except Exception as exc:
            raise UserDeclined(
                "The customer lookup failed: " + safe_sql_error(exc, login["password"])
            ) from None
    if row is None:
        raise UserDeclined(f"No customer was found for CustomerId {customer_id}.")
    record = {column: row[index] for index, column in enumerate(CUSTOMER_COLUMNS)}
    return details_from_record(record)


def load_choice_lists(
    cursor,
    config: dict[str, str],
    password: str = "",
) -> tuple[list[str], list[tuple[int, str]], list[str]]:
    table = require_identifier(config["table"], "customer table")
    try:
        country_rows = cursor.execute(
            f"SELECT DISTINCT Country FROM {table} "
            "WHERE Country IS NOT NULL AND LTRIM(RTRIM(Country)) <> N'' "
            "ORDER BY Country"
        ).fetchall()
        company_rows = cursor.execute(
            "SELECT CompanyId, CompanyName FROM DimCompany "
            "WHERE CompanyName IS NOT NULL AND LTRIM(RTRIM(CompanyName)) <> N'' "
            "ORDER BY CompanyName"
        ).fetchall()
        browser_rows = cursor.execute(
            "SELECT BrowserName FROM DimBrowser "
            "WHERE BrowserName IS NOT NULL AND LTRIM(RTRIM(BrowserName)) <> N'' "
            "ORDER BY BrowserName"
        ).fetchall()
    except Exception as exc:
        raise UserDeclined(
            "The lookup lists failed: " + safe_sql_error(exc, password)
        ) from None
    countries = [str(row[0]).strip() for row in country_rows if row[0] is not None and str(row[0]).strip()]
    companies = [
        (int(row[0]), str(row[1]).strip())
        for row in company_rows
        if row[0] is not None and row[1] is not None and str(row[1]).strip()
    ]
    browsers = [str(row[0]).strip() for row in browser_rows if row[0] is not None and str(row[0]).strip()]
    if not countries:
        raise UserDeclined("No countries were found in DimCustomer.")
    if not companies:
        raise UserDeclined("No companies were found in DimCompany.")
    if not browsers:
        raise UserDeclined("No browsers were found in DimBrowser.")
    return countries, companies, browsers


def load_eligible_customers(
    cursor,
    config: dict[str, str],
    country: str,
    company_id: int,
    password: str = "",
) -> list[SignupDetails]:
    table = require_identifier(config["table"], "customer table")
    fact_table = require_identifier(config["fact_table"], "fact table")
    customer_select = ", ".join(f"c.{column}" for column in CUSTOMER_COLUMNS)
    query = (
        f"SELECT {customer_select} FROM {table} c "
        "WHERE c.Country = ? "
        "AND c.PhoneNumber IS NOT NULL "
        "AND LTRIM(RTRIM(CAST(c.PhoneNumber AS nvarchar(255)))) <> N'' "
        f"AND NOT EXISTS (SELECT 1 FROM {fact_table} f "
        "WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ? "
        "AND f.RundDate = CAST(GETDATE() AS date) "
        "AND f.SendCodeStatus = N'Successful') "
        f"AND (NOT EXISTS (SELECT 1 FROM {fact_table} f "
        "WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ? "
        "AND f.RundDate = CAST(GETDATE() AS date)) "
        f"OR EXISTS (SELECT 1 FROM {fact_table} f "
        "WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ? "
        "AND f.RundDate = CAST(GETDATE() AS date) "
        "AND f.SendCodeStatus = N'Fail')) "
        "ORDER BY c.CustomerId"
    )
    try:
        rows = cursor.execute(query, country, company_id, company_id, company_id).fetchall()
    except Exception as exc:
        raise UserDeclined(
            "The eligible customer lookup failed: " + safe_sql_error(exc, password)
        ) from None
    customers: list[SignupDetails] = []
    for row in rows:
        record = {column: row[index] for index, column in enumerate(CUSTOMER_COLUMNS)}
        try:
            customers.append(details_from_record(record))
        except UserDeclined:
            continue
    return customers


def company_id_for_name(companies: Sequence[tuple[int, str]], company_name: str) -> int:
    for company_id, name in companies:
        if name == company_name:
            return company_id
    raise UserDeclined(f"{company_name} was not found in DimCompany.")


def insert_fact_login(
    customer_id: int,
    browser_choice: str,
    successful: bool,
    company_name: str,
) -> None:
    """Write FactLogin after retries. Fail updates today's SendCodeStatus and SendCodeTime."""
    from assistant.browser import BROWSER_LABELS

    if not isinstance(customer_id, int) or customer_id < 0:
        raise UserDeclined("FactLogin was not written. CustomerId is missing.")
    login = read_sql_login(LOGIN_PATH)
    config = read_sql_config(CONFIG_PATH)
    fact_table = require_identifier(config["fact_table"], "fact table")
    browser_name = BROWSER_LABELS.get(browser_choice, browser_choice)
    status = "Successful" if successful else "Fail"
    with sql_connection(config, login) as connection:
        try:
            cursor = connection.cursor()
            company_id = cursor.execute(
                "SELECT CompanyId FROM DimCompany WHERE CompanyName = ?",
                company_name,
            ).fetchone()
            browser_id = cursor.execute(
                "SELECT BrowserId FROM DimBrowser WHERE BrowserName = ?",
                browser_name,
            ).fetchone()
            if company_id is None:
                raise UserDeclined(
                    f"FactLogin was not written. {company_name} was not found in DimCompany."
                )
            if browser_id is None:
                raise UserDeclined(
                    f"FactLogin was not written. {browser_name} was not found in DimBrowser."
                )
            company_key = int(company_id[0])
            browser_key = int(browser_id[0])
            if not successful:
                existing = cursor.execute(
                    f"SELECT 1 FROM {fact_table} "
                    "WHERE CustomerId = ? AND CompanyId = ? "
                    "AND RundDate = CAST(GETDATE() AS date)",
                    customer_id,
                    company_key,
                ).fetchone()
                if existing is not None:
                    cursor.execute(
                        f"UPDATE {fact_table} "
                        "SET SendCodeStatus = N'Fail', SendCodeTime = GETDATE(), "
                        "BrowerId = ? "
                        "WHERE CustomerId = ? AND CompanyId = ? "
                        "AND RundDate = CAST(GETDATE() AS date)",
                        browser_key,
                        customer_id,
                        company_key,
                    )
                    connection.commit()
                    return
            cursor.execute(
                "INSERT INTO "
                + fact_table
                + " (CustomerId, CompanyId, BrowerId, RundDate, SendCodeStatus, SendCodeTime) "
                "VALUES (?, ?, ?, CAST(GETDATE() AS date), ?, GETDATE())",
                customer_id,
                company_key,
                browser_key,
                status,
            )
            connection.commit()
        except UserDeclined:
            raise
        except Exception as exc:
            raise UserDeclined(
                "FactLogin was not written: " + safe_sql_error(exc, str(login["password"]))
            ) from None


def read_sql_login(path: Path) -> dict[str, str | bool]:
    if not path.is_file():
        raise UserDeclined("SQL login file was not found.")
    username = ""
    password = ""
    encryption = ""
    trust = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        lower = line.lower()
        if lower.startswith("username:"):
            username = line.split(":", 1)[1].strip()
        elif lower.startswith("password:"):
            password = line.split(":", 1)[1].strip()
        elif lower.startswith("encryption:"):
            encryption = line.split(":", 1)[1].strip().lower()
        elif lower == "trust server certificate":
            trust = True
    if not username or not password:
        raise UserDeclined("SQL login file is missing the username or password.")
    if encryption != "mandatory" or not trust:
        raise UserDeclined("SQL login file is missing the connection security settings.")
    return {
        "username": username,
        "password": password,
        "encrypt": True,
        "trust": True,
    }


def read_sql_config(path: Path) -> dict[str, str]:
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise UserDeclined("SQL configuration could not be read.") from exc
    config = {
        "server": str(loaded.get("server", "")).strip(),
        "database": str(loaded.get("database", "")).strip(),
        "table": str(loaded.get("table", "")).strip(),
        "fact_table": str(loaded.get("fact_table", "FactLogin")).strip() or "FactLogin",
    }
    if not all(config.values()):
        raise UserDeclined("SQL configuration is missing the server, database, or table.")
    return config


@contextmanager
def sql_connection(config: dict[str, str], login: dict[str, str | bool]) -> Iterator:
    try:
        connection = pyodbc.connect(connection_string(config, login), timeout=15)
    except Exception as exc:
        raise UserDeclined(
            "SQL Server did not connect: " + safe_sql_error(exc, str(login["password"]))
        ) from None
    try:
        yield connection
    finally:
        connection.close()


def open_sql() -> tuple[object, dict[str, str], dict[str, str | bool]]:
    login = read_sql_login(LOGIN_PATH)
    config = read_sql_config(CONFIG_PATH)
    try:
        connection = pyodbc.connect(connection_string(config, login), timeout=15)
    except Exception as exc:
        raise UserDeclined(
            "SQL Server did not connect: " + safe_sql_error(exc, str(login["password"]))
        ) from None
    return connection, config, login


def require_identifier(name: str, label: str) -> str:
    if not IDENTIFIER.fullmatch(name):
        raise UserDeclined(f"The {label} name is not valid.")
    return name


def connection_string(config: dict[str, str], login: dict[str, str | bool]) -> str:
    driver = sql_server_driver()
    return (
        f"DRIVER={{{driver}}};"
        f"SERVER={config['server']};"
        f"DATABASE={config['database']};"
        f"UID={odbc_brace(str(login['username']))};"
        f"PWD={odbc_brace(str(login['password']))};"
        "Encrypt=yes;"
        "TrustServerCertificate=yes;"
    )


def sql_server_driver() -> str:
    installed = {name.lower(): name for name in pyodbc.drivers()}
    for preferred in (
        "odbc driver 18 for sql server",
        "odbc driver 17 for sql server",
        "sql server",
    ):
        if preferred in installed:
            return installed[preferred]
    raise UserDeclined("No SQL Server ODBC driver is installed.")


def odbc_brace(value: str) -> str:
    return "{" + value.replace("}", "}}") + "}"


def safe_sql_error(exc: Exception, password: str) -> str:
    message = str(exc).replace(password, "********") if password else str(exc)
    return message or exc.__class__.__name__
