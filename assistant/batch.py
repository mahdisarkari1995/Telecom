"""Sequential eligible-customer batch. One headed browser at a time."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from assistant.customer import SignupDetails, prompt_customer_action, print_details
from assistant.execution import refuse_http_fallback
from assistant.reporting import Reporter
from assistant.verification import send_code_was_attempted

STATUS_SUCCESS = "successful"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"
STATUS_DRY_RUN = "dry_run"
MAX_FAIL_RETRIES = 3


@dataclass
class BatchSummary:
    eligible: int
    successful: int = 0
    failed: int = 0
    skipped: int = 0
    checked: int = 0
    stopped: bool = False
    seen_ids: set[int] = field(default_factory=set)

    @property
    def processed(self) -> int:
        return self.successful + self.failed + self.checked

    def record(self, status: str) -> None:
        if status == STATUS_SUCCESS:
            self.successful += 1
        elif status == STATUS_SKIPPED:
            self.skipped += 1
        elif status == STATUS_DRY_RUN:
            self.checked += 1
        else:
            self.failed += 1

    def lines(self) -> list[str]:
        rows = [
            "Batch summary",
            f"  Eligible: {self.eligible}",
            f"  Processed: {self.processed}",
            f"  Successful: {self.successful}",
            f"  Failed: {self.failed}",
            f"  Skipped: {self.skipped}",
        ]
        if self.checked:
            rows.append(f"  Dry-run checked: {self.checked}")
        return rows


def dedupe_customers(customers: list[SignupDetails]) -> list[SignupDetails]:
    seen: set[int] = set()
    unique: list[SignupDetails] = []
    for customer in customers:
        if customer.customer_id in seen:
            continue
        seen.add(customer.customer_id)
        unique.append(customer)
    return unique


def run_batch(
    customers: list[SignupDetails],
    run_customer: Callable[[SignupDetails], tuple[str, str]],
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
    input_func=input,
    automatic: bool = True,
) -> BatchSummary:
    queue = dedupe_customers(customers)
    summary = BatchSummary(eligible=len(queue))
    failed: list[tuple[SignupDetails, str]] = []
    for index, customer in enumerate(queue, start=1):
        if summary.stopped:
            summary.record(STATUS_SKIPPED)
            continue
        reporter.status(f"Processing customer {index} of {summary.eligible}.")
        if customer.customer_id in summary.seen_ids:
            reporter.status(f"CustomerId {customer.customer_id} already processed in this batch. Skipped.")
            summary.record(STATUS_SKIPPED)
            continue
        summary.seen_ids.add(customer.customer_id)
        print_details(customer, index, summary.eligible)
        action = "continue" if automatic else prompt_customer_action(input_func)
        if action == "quit":
            summary.stopped = True
            summary.record(STATUS_SKIPPED)
            reporter.status("Batch stopped by operator. Remaining customers were skipped.")
            continue
        if action == "skip":
            reporter.status(f"CustomerId {customer.customer_id} skipped.")
            summary.record(STATUS_SKIPPED)
            continue
        status, message = execute_customer(customer, run_customer)
        reporter.status(message)
        if status == STATUS_FAILED:
            failed.append((customer, message))
            continue
        record_outcome(customer, status, message, after_customer, reporter)
        summary.record(status)
    retry_failed_customers(failed, summary, run_customer, after_customer, reporter)
    for line in summary.lines():
        reporter.status(line)
    return summary


def execute_customer(
    customer: SignupDetails,
    run_customer: Callable[[SignupDetails], tuple[str, str]],
) -> tuple[str, str]:
    try:
        status, message = run_customer(customer)
    except Exception as exc:
        status, message = STATUS_FAILED, f"Customer failed: {exc}"
    refuse_http_fallback(message)
    if status not in {STATUS_SUCCESS, STATUS_FAILED, STATUS_SKIPPED, STATUS_DRY_RUN}:
        status = STATUS_FAILED
    return status, message


def record_outcome(
    customer: SignupDetails,
    status: str,
    message: str,
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
) -> None:
    try:
        after_customer(customer, status, message)
    except Exception as exc:
        reporter.status(f"Outcome could not be recorded: {exc}")


def retry_failed_customers(
    failed: list[tuple[SignupDetails, str]],
    summary: BatchSummary,
    run_customer: Callable[[SignupDetails], tuple[str, str]],
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
) -> None:
    if not failed:
        return
    if summary.stopped:
        failed.clear()
        return
    noun = "customer" if len(failed) == 1 else "customers"
    reporter.status(
        f"Retrying {len(failed)} failed {noun} up to {MAX_FAIL_RETRIES} times."
    )
    for customer, last_message in failed:
        status = STATUS_FAILED
        message = last_message
        recovered = False
        for attempt in range(1, MAX_FAIL_RETRIES + 1):
            reporter.status(
                f"Retry {attempt} of {MAX_FAIL_RETRIES} for CustomerId {customer.customer_id}."
            )
            status, message = execute_customer(customer, run_customer)
            reporter.status(message)
            if status != STATUS_FAILED:
                recovered = True
                break
        if not recovered:
            if send_code_was_attempted(message):
                record_outcome(customer, STATUS_FAILED, message, after_customer, reporter)
                summary.record(STATUS_FAILED)
            else:
                reporter.status(
                    f"CustomerId {customer.customer_id}: FactLogin was not written. "
                    "Send code was not requested."
                )
                summary.record(STATUS_SKIPPED)
            continue
        record_outcome(customer, status, message, after_customer, reporter)
        summary.record(status)
