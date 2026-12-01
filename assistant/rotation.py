"""Alternate Ethiopia and Algeria eligible lists in batches of up to 6."""

from __future__ import annotations

import random
from collections.abc import Iterator
from typing import Callable

from assistant.batch import (
    STATUS_FAILED,
    STATUS_SKIPPED,
    BatchSummary,
    dedupe_customers,
    execute_customer,
    record_outcome,
    MAX_FAIL_RETRIES,
)
from assistant.browser import BROWSER_LABELS, ROTATION_BROWSERS
from assistant.customer import SignupDetails, print_details
from assistant.proxy_pool import ROTATION_COUNTRIES
from assistant.reporting import Reporter
from assistant.verification import (
    is_unknown_send_error,
    is_verification_blocked,
    send_code_was_attempted,
)

MAX_BATCH = 6
MIN_PREFERRED_BATCH = 6
_active_proxy_country: str | None = None
_active_browser: str | None = None
_browser_cycle: tuple[str, ...] = ROTATION_BROWSERS


def next_batch_size(remaining: int, rng: random.Random | None = None) -> int:
    """Take up to 6. If fewer remain, take them all."""
    del rng
    if remaining <= 0:
        return 0
    return min(remaining, MAX_BATCH)


def other_rotation_country(country: str) -> str:
    order = ROTATION_COUNTRIES
    if country not in order:
        return order[0]
    return order[(order.index(country) + 1) % len(order)]


def active_proxy_country(phone_country: str | None = None) -> str | None:
    """Proxy geo currently in use. May differ from the phone country after a site block."""
    return _active_proxy_country or phone_country


def active_browser() -> str:
    if _active_browser:
        return _active_browser
    if _browser_cycle:
        return _browser_cycle[0]
    return ROTATION_BROWSERS[0]


def next_rotation_browser(current: str | None = None) -> str:
    cycle = _browser_cycle or ROTATION_BROWSERS
    cur = current if current is not None else _active_browser
    if cur not in cycle:
        return cycle[0]
    return cycle[(cycle.index(cur) + 1) % len(cycle)]


def iter_country_batches(
    queues: dict[str, list[SignupDetails]],
    rng: random.Random | None = None,
    order: tuple[str, ...] = ROTATION_COUNTRIES,
) -> Iterator[tuple[str, int, int, list[SignupDetails]]]:
    """Yield (country, start_index, end_index, batch). Indexes are 0-based slices."""
    prepared = {
        country: dedupe_customers(list(queues.get(country, [])))
        for country in order
    }
    index = {country: 0 for country in order}
    while True:
        progressed = False
        for country in order:
            total = len(prepared[country])
            used = index[country]
            remaining = total - used
            size = next_batch_size(remaining, rng)
            if size <= 0:
                continue
            start = used
            end = used + size
            batch = prepared[country][start:end]
            index[country] = end
            progressed = True
            yield country, start, end, batch
        if not progressed:
            return


def run_rotating_batches(
    queues: dict[str, list[SignupDetails]],
    run_customer: Callable[[SignupDetails], tuple[str, str]],
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
    on_country=None,
    rng: random.Random | None = None,
    browsers: tuple[str, ...] | None = None,
) -> BatchSummary:
    global _active_proxy_country, _active_browser, _browser_cycle
    prepared = {
        country: dedupe_customers(list(queues.get(country, [])))
        for country in ROTATION_COUNTRIES
    }
    index = {country: 0 for country in ROTATION_COUNTRIES}
    summary = BatchSummary(eligible=sum(len(items) for items in prepared.values()))
    if summary.eligible == 0:
        for line in summary.lines():
            reporter.status(line)
        return summary
    _browser_cycle = tuple(browsers) if browsers else ROTATION_BROWSERS
    if not _browser_cycle:
        _browser_cycle = ROTATION_BROWSERS
    _active_proxy_country = None
    _active_browser = None
    requeue_counts: dict[int, int] = {}
    unknown_counts: dict[int, int] = {}
    prefer = ROTATION_COUNTRIES[0]
    while True:
        country = _next_country_with_remaining(prefer, prepared, index)
        if country is None:
            break
        prefer = None
        total = len(prepared[country])
        start = index[country]
        size = next_batch_size(total - start, rng)
        if size <= 0:
            continue
        end = start + size
        batch = prepared[country][start:end]
        if _active_browser is None:
            _use_browser(_browser_cycle[0])
        reporter.status(
            f"{country} {start + 1}-{end} of {total} via {_browser_label(active_browser())}."
        )
        proxy_country = _active_proxy_country or country
        _use_proxy_country(proxy_country, on_country)
        failed: list[tuple[SignupDetails, str]] = []
        blocked = False
        for offset, customer in enumerate(batch):
            if summary.stopped:
                summary.record(STATUS_SKIPPED)
                index[country] = start + offset + 1
                continue
            position = start + offset + 1
            reporter.status(
                f"Processing {country} customer {position} of {total}."
            )
            if customer.customer_id in summary.seen_ids:
                reporter.status(
                    f"CustomerId {customer.customer_id} already processed in this batch. Skipped."
                )
                summary.record(STATUS_SKIPPED)
                index[country] = start + offset + 1
                continue
            summary.seen_ids.add(customer.customer_id)
            print_details(customer, position, total)
            try:
                status, message = execute_customer(customer, run_customer)
            except Exception as exc:
                status, message = STATUS_FAILED, f"Customer failed: {exc}"
            reporter.status(message)
            index[country] = start + offset + 1
            if is_verification_blocked(message):
                record_outcome(customer, STATUS_FAILED, message, after_customer, reporter)
                summary.record(STATUS_FAILED)
                leftover = [item for item, _reason in failed]
                failed.clear()
                _requeue_unfinished(
                    leftover, country, prepared, index, summary, reporter
                )
                prefer = _switch_after_block(country, prepared, index, on_country, reporter)
                blocked = True
                break
            if is_unknown_send_error(message):
                leftover = [item for item, _reason in failed]
                failed.clear()
                prefer = _handle_unknown_send(
                    customer,
                    message,
                    leftover,
                    country,
                    prepared,
                    index,
                    summary,
                    after_customer,
                    reporter,
                    unknown_counts,
                )
                blocked = True
                break
            if status == STATUS_FAILED:
                if not send_code_was_attempted(message):
                    count = requeue_counts.get(customer.customer_id, 0) + 1
                    requeue_counts[customer.customer_id] = count
                    if count >= max(len(_browser_cycle), 1):
                        reporter.status(
                            f"CustomerId {customer.customer_id}: FactLogin was not written. "
                            "Send code was not requested."
                        )
                        summary.record(STATUS_SKIPPED)
                    else:
                        _requeue_unfinished(
                            [customer], country, prepared, index, summary, reporter
                        )
                    continue
                failed.append((customer, message))
                continue
            record_outcome(customer, status, message, after_customer, reporter)
            summary.record(status)
        if blocked:
            continue
        blocked_during_retry = _retry_until_block(
            failed, summary, run_customer, after_customer, reporter, country,
            prepared, index, on_country, unknown_counts,
        )
        if blocked_during_retry:
            prefer = blocked_during_retry
            continue
        prefer = other_rotation_country(country)
        _use_browser(next_rotation_browser())
        if _active_proxy_country and _active_proxy_country != prefer:
            _active_proxy_country = None
    _active_proxy_country = None
    _active_browser = None
    for line in summary.lines():
        reporter.status(line)
    return summary


def _next_country_with_remaining(
    prefer: str | None,
    prepared: dict[str, list[SignupDetails]],
    index: dict[str, int],
) -> str | None:
    order = ROTATION_COUNTRIES
    start_name = prefer if prefer in order else order[0]
    start = order.index(start_name)
    for step in range(len(order)):
        country = order[(start + step) % len(order)]
        if index[country] < len(prepared[country]):
            return country
    return None


def _use_proxy_country(country: str, on_country) -> None:
    global _active_proxy_country
    changed = country != _active_proxy_country
    _active_proxy_country = country
    if changed and on_country is not None:
        on_country(country)


def _use_browser(browser: str) -> None:
    global _active_browser
    _active_browser = browser


def _browser_label(browser: str) -> str:
    return BROWSER_LABELS.get(browser, browser)


def _switch_after_block(
    blocked_country: str,
    prepared: dict[str, list[SignupDetails]],
    index: dict[str, int],
    on_country,
    reporter: Reporter,
) -> str:
    other = other_rotation_country(blocked_country)
    nxt = next_rotation_browser()
    reporter.status(
        f"{blocked_country} verification blocked. "
        f"Switching to {other} proxy and {_browser_label(nxt)}."
    )
    _use_proxy_country(other, on_country)
    _use_browser(nxt)
    if index[other] < len(prepared[other]):
        return other
    return blocked_country


def _handle_unknown_send(
    customer: SignupDetails,
    message: str,
    leftover: list[SignupDetails],
    country: str,
    prepared: dict[str, list[SignupDetails]],
    index: dict[str, int],
    summary: BatchSummary,
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
    unknown_counts: dict[int, int],
) -> str:
    """Switch Firefox → Chrome → Edge. Do not retry the same browser."""
    unknown_counts[customer.customer_id] = unknown_counts.get(customer.customer_id, 0) + 1
    tried = unknown_counts[customer.customer_id]
    if tried >= max(len(_browser_cycle), 1):
        record_outcome(customer, STATUS_FAILED, message, after_customer, reporter)
        summary.record(STATUS_FAILED)
        _requeue_unfinished(leftover, country, prepared, index, summary, reporter)
    else:
        _requeue_unfinished(
            [customer, *leftover], country, prepared, index, summary, reporter
        )
    nxt = next_rotation_browser()
    reporter.status(
        f"Unknown Send code result. Switching to {_browser_label(nxt)}."
    )
    _use_browser(nxt)
    return country


def _requeue_unfinished(
    customers: list[SignupDetails],
    country: str,
    prepared: dict[str, list[SignupDetails]],
    index: dict[str, int],
    summary: BatchSummary,
    reporter: Reporter,
) -> None:
    """Keep phones in the country queue. Do not write FactLogin Fail for them."""
    if not customers:
        return
    current = index[country]
    queue = prepared[country]
    future_ids = {item.customer_id for item in queue[current:]}
    restored: list[SignupDetails] = []
    for customer in customers:
        summary.seen_ids.discard(customer.customer_id)
        if customer.customer_id in future_ids:
            continue
        restored.append(customer)
        future_ids.add(customer.customer_id)
    if not restored:
        return
    prepared[country] = queue[:current] + restored + queue[current:]
    noun = "phone" if len(restored) == 1 else "phones"
    reporter.status(
        f"Leaving {len(restored)} {country} {noun} in the queue. "
        "FactLogin Fail was not written for phones that did not finish Send code."
    )


def _retry_until_block(
    failed: list[tuple[SignupDetails, str]],
    summary: BatchSummary,
    run_customer: Callable[[SignupDetails], tuple[str, str]],
    after_customer: Callable[[SignupDetails, str, str], None],
    reporter: Reporter,
    country: str,
    prepared: dict[str, list[SignupDetails]],
    index: dict[str, int],
    on_country,
    unknown_counts: dict[int, int],
) -> str | None:
    if not failed:
        return None
    if summary.stopped:
        leftover = [item for item, _reason in failed]
        failed.clear()
        _requeue_unfinished(leftover, country, prepared, index, summary, reporter)
        return None
    noun = "customer" if len(failed) == 1 else "customers"
    reporter.status(
        f"Retrying {len(failed)} failed {noun} up to {MAX_FAIL_RETRIES} times."
    )
    pending = list(failed)
    failed.clear()
    for pending_index, (customer, last_message) in enumerate(pending):
        status = STATUS_FAILED
        message = last_message
        recovered = False
        for attempt in range(1, MAX_FAIL_RETRIES + 1):
            reporter.status(
                f"Retry {attempt} of {MAX_FAIL_RETRIES} for CustomerId {customer.customer_id}."
            )
            status, message = execute_customer(customer, run_customer)
            reporter.status(message)
            if is_verification_blocked(message):
                record_outcome(customer, STATUS_FAILED, message, after_customer, reporter)
                summary.record(STATUS_FAILED)
                leftover = [item for item, _reason in pending[pending_index + 1 :]]
                _requeue_unfinished(leftover, country, prepared, index, summary, reporter)
                return _switch_after_block(
                    country, prepared, index, on_country, reporter
                )
            if is_unknown_send_error(message):
                leftover = [item for item, _reason in pending[pending_index + 1 :]]
                return _handle_unknown_send(
                    customer,
                    message,
                    leftover,
                    country,
                    prepared,
                    index,
                    summary,
                    after_customer,
                    reporter,
                    unknown_counts,
                )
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
    return None
