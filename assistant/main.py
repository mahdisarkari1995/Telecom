"""Run the TikTok signup assistant."""

from __future__ import annotations

import argparse
import sys

from assistant.batch import (
    STATUS_DRY_RUN,
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
)
from assistant.browser import (
    BROWSER_LABELS,
    launch_browser,
    rotation_browsers_from_dim,
)
from assistant.customer import SignupDetails, UserDeclined
from assistant.execution import BROWSER_ASSISTANT, combined_path_detail, path_line
from assistant.http_prelude import run_http_prelude
from assistant.database import (
    choose_from_list,
    company_id_for_name,
    insert_fact_login,
    load_choice_lists,
    load_eligible_customers,
    open_sql,
)
from assistant.proxy_pool import ROTATION_COUNTRIES, require_proxies_for_queues
from assistant.reporting import Reporter, mask_text
from assistant.rotation import active_browser, active_proxy_country, run_rotating_batches
from assistant.steps import run_workflow


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Guide a TikTok phone signup in a chosen browser.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Stop after checking the filled form. Does not request an SMS code.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    reporter = Reporter()
    reporter.status(combined_path_detail())
    try:
        company_name, browsers, queues = prompt_run()
        total = sum(len(items) for items in queues.values())
        labels = ", ".join(BROWSER_LABELS.get(item, item) for item in browsers)
        reporter.status(
            f"Starting {total} customers for Ethiopia/Algeria / {company_name} today, "
            "in alternating batches of up to 6 successful tries."
        )
        reporter.status(f"Cycling headed {labels} with each country batch.")
        run_http_prelude(reporter)
        reporter.status(path_line(BROWSER_ASSISTANT))
        reporter.status(
            f"[Path] {BROWSER_ASSISTANT} runs every eligible customer automatically. "
            "CAPTCHA stays human-only if TikTok shows it."
        )
    except UserDeclined as exc:
        reporter.status(str(exc))
        reporter.status("Workflow stopped. No account creation was confirmed.")
        return 1

    def on_country(country: str) -> None:
        from assistant.desktop import start_firefox_local_proxy

        start_firefox_local_proxy(reporter, country=country)

    summary = run_rotating_batches(
        queues,
        run_customer=lambda customer: run_one_customer(
            customer, active_browser(), args.dry_run, reporter
        ),
        after_customer=lambda customer, status, message: record_fact_login_after_run(
            customer, active_browser(), company_name, status, message, args.dry_run, reporter
        ),
        reporter=reporter,
        on_country=on_country,
        browsers=browsers,
    )
    return 1 if summary.failed else 0


def prompt_run(input_func=input) -> tuple[str, tuple[str, ...], dict[str, list[SignupDetails]]]:
    from assistant.import_customers import prompt_excel_import

    prompt_excel_import(input_func)
    connection, config, login = open_sql()
    try:
        cursor = connection.cursor()
        countries, companies, browsers = load_choice_lists(
            cursor, config, str(login["password"])
        )
        company_name = choose_from_list(
            "Company", [name for _company_id, name in companies], input_func
        )
        company_id = company_id_for_name(companies, company_name)
        browsers = rotation_browsers_from_dim(browsers)
        queues: dict[str, list[SignupDetails]] = {}
        for name in ROTATION_COUNTRIES:
            actual = _sql_country_name(name, countries)
            queues[name] = load_eligible_customers(
                cursor, config, actual, company_id, str(login["password"])
            )
    finally:
        connection.close()
    if not any(queues.values()):
        raise UserDeclined(
            "No eligible customers were found for Ethiopia or Algeria for that company."
        )
    require_proxies_for_queues(queues)
    for name in ROTATION_COUNTRIES:
        noun = "person" if len(queues[name]) == 1 else "people"
        print(
            f"{name}: {len(queues[name])} {noun} in DimCustomer are eligible to Send code "
            f"for {company_name} today.",
            flush=True,
        )
    labels = ", ".join(BROWSER_LABELS.get(item, item) for item in browsers)
    print("Starting Ethiopia then Algeria in batches of up to 6.", flush=True)
    print(f"Cycling {labels}.", flush=True)
    return company_name, browsers, queues


def _sql_country_name(wanted: str, countries: list[str]) -> str:
    for item in countries:
        if item.lower() == wanted.lower():
            return item
    return wanted


def run_one_customer(
    customer: SignupDetails,
    browser_name: str,
    dry_run: bool,
    reporter: Reporter,
) -> tuple[str, str]:
    label = BROWSER_LABELS.get(browser_name, browser_name)
    reporter.status(path_line(BROWSER_ASSISTANT))
    reporter.status(
        f"[Path] {BROWSER_ASSISTANT} launching headed {label} for CustomerId {customer.customer_id}."
    )
    if browser_name in ("firefox", "chrome", "edge"):
        from assistant.desktop import close_firefox, run_desktop_workflow

        reporter.status(
            f"[Path] {BROWSER_ASSISTANT} using local-proxy {label} after HTTP_LAB. "
            "Log in, Sign up, and Use phone clicks are skipped."
        )
        try:
            return run_desktop_workflow(
                customer, reporter, dry_run=dry_run, browser=browser_name
            )
        except Exception as exc:
            return STATUS_FAILED, f"Customer failed: {mask_text(str(exc), customer.secrets)}"
        finally:
            close_firefox(reporter)

    from assistant.desktop import local_proxy_url, start_firefox_local_proxy

    proxy_url = local_proxy_url()
    if not proxy_url:
        start_firefox_local_proxy(
            reporter, country=active_proxy_country(customer.country)
        )
        proxy_url = local_proxy_url()
    if not proxy_url:
        return STATUS_FAILED, "Customer failed. Local proxy did not start."
    reporter.status(
        f"[Path] {BROWSER_ASSISTANT} using local-proxy {label} after HTTP_LAB. "
        "Log in, Sign up, and Use phone clicks are skipped."
    )
    try:
        session = launch_browser(browser_name, local_proxy_url=proxy_url)
    except Exception as exc:
        reporter.status(f"{label} did not start: {exc}")
        return STATUS_FAILED, "Customer failed. Browser did not start."

    try:
        return run_workflow(session, customer, reporter, dry_run=dry_run)
    except Exception as exc:
        return STATUS_FAILED, f"Customer failed: {mask_text(str(exc), customer.secrets)}"
    finally:
        session.close()


def record_fact_login_after_run(
    customer: SignupDetails,
    browser_name: str,
    company_name: str,
    status: str,
    message: str,
    dry_run: bool,
    reporter: Reporter,
) -> None:
    from assistant.verification import send_code_was_attempted

    if dry_run or status in {STATUS_SKIPPED, STATUS_DRY_RUN}:
        return
    if status != STATUS_SUCCESS and not send_code_was_attempted(message):
        reporter.step(
            6,
            "FactLogin was not written. Send code was not requested for this phone.",
        )
        return
    successful = status == STATUS_SUCCESS
    try:
        insert_fact_login(customer.customer_id, browser_name, successful, company_name)
    except UserDeclined as exc:
        reporter.step(6, str(exc))
        return
    recorded = "Successful" if successful else "Fail"
    if successful:
        reporter.step(6, f"FactLogin recorded as {recorded}.")
    else:
        reporter.step(
            6,
            "FactLogin SendCodeStatus=Fail and SendCodeTime updated after retries.",
        )


if __name__ == "__main__":
    sys.exit(main())
