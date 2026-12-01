"""Ask country like the Firefox project and count DimCustomer rows eligible to Send code."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from assistant.customer import UserDeclined
from assistant.database import (
    choose_from_list,
    company_id_for_name,
    load_choice_lists,
    load_eligible_customers,
    open_sql,
)

POLICY = (
    "Eligible to Send code: DimCustomer has a phone number, and there is no Successful "
    "FactLogin today for the chosen company (first attempt today, or Fail today without Successful)."
)


def prompt_eligible(input_func: Callable[..., str] = input) -> dict[str, Any]:
    connection, config, login = open_sql()
    try:
        cursor = connection.cursor()
        countries, companies, _browsers = load_choice_lists(
            cursor, config, str(login["password"])
        )
        country = choose_from_list("Country", countries, input_func)
        company_name = choose_from_list(
            "Company", [name for _company_id, name in companies], input_func
        )
        company_id = company_id_for_name(companies, company_name)
        customers = load_eligible_customers(
            cursor, config, country, company_id, str(login["password"])
        )
    finally:
        connection.close()
    return {
        "country": country,
        "company": company_name,
        "customers": customers,
        "count": len(customers),
        "customer_ids": [item.customer_id for item in customers],
        "names": [item.full_name for item in customers],
    }


def print_eligible(result: dict[str, Any]) -> None:
    print("[Path] HTTP_LAB")
    print(
        "[Path] HTTP_LAB is count-only. It does not open a browser or Send code. "
        "For signup run: python -m assistant"
    )
    print(POLICY)
    print(
        f"{result['count']} people in DimCustomer are eligible to Send code "
        f"for {result['country']} / {result['company']} today."
    )
    for index, customer_id in enumerate(result["customer_ids"], start=1):
        name = result["names"][index - 1]
        print(f"  {index}. CustomerId {customer_id} {name}")
    print("This lab does not click Send code or POST unofficial signup APIs.")
