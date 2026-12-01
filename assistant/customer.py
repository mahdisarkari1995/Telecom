"""Turn a customer row into signup details and ask the operator to confirm it."""

from __future__ import annotations

import calendar
import csv
import getpass
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from assistant.reporting import PROJECT_ROOT, mask_phone

DEFAULT_CUSTOMER = PROJECT_ROOT / "sample_customer.csv"

MONTH_NAMES = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

# Names match dimcustomer.Country and the TikTok country list.
COUNTRY_CALLING_CODES = {
    "algeria": "213",
    "egypt": "20",
    "ethiopia": "251",
    "tunisia": "216",
}


class UserDeclined(Exception):
    """The operator stopped before any signup submit."""


@dataclass
class SignupDetails:
    customer_id: int
    full_name: str
    gender: str
    month_index: int
    month_name: str
    day: int
    year: int
    country: str
    calling_code: str
    national_number: str
    full_phone: str

    @property
    def masked_phone(self) -> str:
        return mask_phone(self.calling_code, self.national_number)

    @property
    def secrets(self) -> list[str]:
        values = [
            self.full_phone,
            self.national_number,
            f"+{self.calling_code}{self.national_number}",
            f"{self.calling_code}{self.national_number}",
        ]
        return [value for value in values if value]


def load_customer(path: Path) -> SignupDetails:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        raise UserDeclined(f"No customer row was found in {path.name}.")
    return details_from_record(rows[0])


def details_from_record(record: dict) -> SignupDetails:
    try:
        birthdate = birthdate_text(record["Birthdate"])
        country = plain_text(record["Country"])
        phone = plain_text(record["PhoneNumber"])
        full_name = plain_text(record.get("FullName", ""))
        gender = plain_text(record.get("Gender", ""))
        customer_id = parse_customer_id(record.get("CustomerId"))
    except KeyError as exc:
        raise UserDeclined(f"Customer record is missing the {exc.args[0]} column.") from exc
    month_index, day, year = parse_birthdate(birthdate)
    calling_code = COUNTRY_CALLING_CODES.get(country.lower())
    if not calling_code:
        from assistant.phone import calling_code_from_phone

        calling_code = calling_code_from_phone(phone, country)
    if not calling_code:
        raise UserDeclined(f"No calling code is configured for {country}.")
    national_number = national_digits(phone, calling_code)
    return SignupDetails(
        customer_id=customer_id,
        full_name=full_name,
        gender=gender,
        month_index=month_index,
        month_name=MONTH_NAMES[month_index - 1],
        day=day,
        year=year,
        country=country,
        calling_code=calling_code,
        national_number=national_number,
        full_phone=f"+{calling_code}{national_number}",
    )


def parse_customer_id(value: object) -> int:
    if value is None or str(value).strip() == "":
        raise UserDeclined("Customer record is missing the CustomerId column.")
    text = str(value).strip()
    if not re.fullmatch(r"\d+", text):
        raise UserDeclined("CustomerId must be a number.")
    return int(text)


def plain_text(value: object) -> str:
    if value is None:
        return ""
    return str(value).strip()


def birthdate_text(value: object) -> str:
    if value is None or str(value).strip() == "":
        raise UserDeclined("Birthday must use YYYY-MM-DD.")
    if isinstance(value, datetime):
        return value.date().isoformat()
    text = str(value).strip()
    if " " in text:
        return text.split(" ", 1)[0]
    return text


def parse_birthdate(value: str) -> tuple[int, int, int]:
    try:
        parsed = datetime.strptime(value.strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise UserDeclined("Birthday must use YYYY-MM-DD.") from exc
    last_day = calendar.monthrange(parsed.year, parsed.month)[1]
    if parsed.day > last_day:
        raise UserDeclined("Birthday day is not valid for that month.")
    return parsed.month, parsed.day, parsed.year


def national_digits(phone: str, calling_code: str) -> str:
    digits = re.sub(r"\D", "", phone)
    code = re.sub(r"\D", "", calling_code)
    if digits.startswith(code):
        digits = digits[len(code) :]
    elif digits.startswith("0"):
        digits = digits[1:]
    if not digits:
        raise UserDeclined("Phone number is missing.")
    return digits


def confirm_customer(path: Path, input_func=input) -> SignupDetails:
    return confirm_details(load_customer(path), input_func)


def confirm_batch(count: int, input_func=input) -> None:
    noun = "customer" if count == 1 else "customers"
    print(
        f"{count} eligible {noun} matched the Send code rules "
        "(phone number present; no Successful FactLogin today for this company).",
        flush=True,
    )
    answer = input_func(f"Process {count} eligible {noun}? [Y/n]: ").strip().lower()
    if answer in ("", "y", "yes"):
        return
    raise UserDeclined("The eligible customer list was not accepted.")


def choose_start_count(
    customers: list[SignupDetails],
    country: str,
    company_name: str,
    input_func=input,
) -> list[SignupDetails]:
    """Show how many are eligible for this country/company, then start the number typed in."""
    total = len(customers)
    noun = "person" if total == 1 else "people"
    print(
        f"{total} {noun} in DimCustomer are eligible to Send code "
        f"for {country} / {company_name} today.",
        flush=True,
    )
    while True:
        answer = input_func(f"How many customers to start? (1-{total}): ").strip().lower()
        if answer in ("n", "no", "q", "quit"):
            raise UserDeclined("The eligible customer list was not accepted.")
        if re.fullmatch(r"\d+", answer):
            wanted = int(answer)
            if 1 <= wanted <= total:
                return customers[:wanted]
        print(f"Enter a number from 1 to {total}.", flush=True)


def prompt_customer_action(input_func=input) -> str:
    """Continue, skip this customer, or stop the remaining batch."""
    while True:
        answer = input_func("Start this customer? [Y/skip/quit]: ").strip().lower()
        if answer in ("", "y", "yes"):
            return "continue"
        if answer in ("s", "skip", "n", "no"):
            return "skip"
        if answer in ("q", "quit"):
            return "quit"
        print("Choose Y to start, skip, or quit.", flush=True)


def prompt_operator_verification(input_func=input) -> str:
    """Operator reviews the form and clicks Send code themselves if they choose to."""
    while True:
        answer = input_func(
            "When finished, press Enter to check TikTok's result, or type skip: "
        ).strip().lower()
        if answer in ("s", "skip"):
            return "skip"
        if answer in ("", "check", "y", "yes"):
            return "check"
        print("Press Enter to check TikTok's result, or type skip.", flush=True)


def prompt_send_recheck(input_func=input) -> str:
    while True:
        answer = input_func(
            "TikTok does not show that a code was sent. Press Enter to check again, or type fail/skip: "
        ).strip().lower()
        if answer in ("s", "skip"):
            return "skip"
        if answer in ("f", "fail", "n", "no"):
            return "fail"
        if answer in ("", "check", "y", "yes"):
            return "check"
        print("Press Enter to check again, or type fail or skip.", flush=True)


def print_details(details: SignupDetails, index: int | None = None, total: int | None = None) -> None:
    heading = "Signup record:"
    if index is not None and total is not None:
        heading = f"Signup record ({index}/{total}):"
    print(heading, flush=True)
    print(f"  Name: {details.full_name}", flush=True)
    print(f"  Birthday: {details.month_name} {details.day}, {details.year}", flush=True)
    print(f"  Country: {details.country}", flush=True)
    print(f"  Phone: {details.masked_phone}", flush=True)
    print(
        "Name and gender are kept with the record. The current phone form does not ask for them.",
        flush=True,
    )


def confirm_details(details: SignupDetails, input_func=input) -> SignupDetails:
    print_details(details)
    answer = input_func("Use this signup information? [Y/n]: ").strip().lower()
    if answer in ("", "y", "yes"):
        return details
    if answer not in ("n", "no"):
        raise UserDeclined("The signup information was not accepted.")
    return prompt_replacements(details.customer_id, input_func)


def prompt_replacements(customer_id: int, input_func=input) -> SignupDetails:
    print("Enter the replacement signup details. Leave a line blank to cancel.", flush=True)
    birthdate = input_func("Birthday (YYYY-MM-DD): ").strip()
    country = input_func("Country: ").strip()
    calling_code = re.sub(r"\D", "", input_func("Country/region code (digits): ").strip())
    national_number = re.sub(
        r"\D", "", input_func("Phone number (without country code): ").strip()
    )
    if not all((birthdate, country, calling_code, national_number)):
        raise UserDeclined("A required field was missing.")
    month_index, day, year = parse_birthdate(birthdate)
    return SignupDetails(
        customer_id=customer_id,
        full_name="",
        gender="",
        month_index=month_index,
        month_name=MONTH_NAMES[month_index - 1],
        day=day,
        year=year,
        country=country,
        calling_code=calling_code,
        national_number=national_number,
        full_phone=f"+{calling_code}{national_number}",
    )


def prompt_sms_code() -> str:
    """Read a 6-digit code without echoing or returning it to the log."""
    while True:
        try:
            code = getpass.getpass("Enter the 6-digit code from your phone: ").strip()
        except (EOFError, KeyboardInterrupt) as exc:
            raise UserDeclined("No verification code was entered.") from exc
        if re.fullmatch(r"\d{6}", code):
            return code
        print("[Step 7] Enter the 6-digit code from your phone.", flush=True)
