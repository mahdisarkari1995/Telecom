from __future__ import annotations

import inspect
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.batch import STATUS_FAILED, STATUS_SUCCESS
from assistant.customer import SignupDetails, UserDeclined
from assistant.proxy_pool import (
    credentials_for_country,
    load_proxy_entries,
    proxy_entry_for_country,
    require_proxies_for_queues,
)
from assistant.reporting import Reporter
from assistant.rotation import (
    active_browser,
    active_proxy_country,
    iter_country_batches,
    next_batch_size,
    next_rotation_browser,
    other_rotation_country,
    run_rotating_batches,
)
from assistant.verification import (
    is_unknown_send_error,
    is_verification_blocked,
    send_code_was_attempted,
)
import assistant.rotation as rotation_mod


def _customer(customer_id: int, country: str) -> SignupDetails:
    calling = "251" if country == "Ethiopia" else "213"
    return SignupDetails(
        customer_id=customer_id,
        full_name="Test",
        gender="",
        month_index=4,
        month_name="April",
        day=22,
        year=1996,
        country=country,
        calling_code=calling,
        national_number="12345678",
        full_phone=f"+{calling}12345678",
    )


class _FixedRng:
    def __init__(self, size: int) -> None:
        self.size = size

    def randint(self, low: int, high: int) -> int:
        return min(max(self.size, low), high)


class RotationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.reporter = Reporter(log_path=Path(self.temp.name) / "status.log")
        rotation_mod._active_proxy_country = None
        rotation_mod._active_browser = None
        rotation_mod._browser_cycle = ("firefox", "chrome", "edge")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_proxy_txt_maps_et_and_dz(self) -> None:
        path = Path(self.temp.name) / "proxy.txt"
        path.write_text(
            "username:\n\nuser1\n\nPassword:\n\nsecret_country-et\n\n"
            "Password:\n\nsecret_country-dz\n",
            encoding="utf-8",
        )
        entries = load_proxy_entries(path)
        self.assertEqual(set(entries), {"ethiopia", "algeria"})
        user, password = credentials_for_country("Ethiopia", entries)
        self.assertEqual(user, "user1")
        self.assertTrue(password.endswith("_country-et"))
        _user, algeria = credentials_for_country("Algeria", entries)
        self.assertTrue(algeria.endswith("_country-dz"))

    def test_proxy_txt_uses_per_country_username_and_port(self) -> None:
        path = Path(self.temp.name) / "proxy.txt"
        path.write_text(
            "username:\n\ndz-user\n\nPassword:\n\ndz-secret_country-dz\n\n"
            "username:\n\net-user\n\nproxy:\n\ngeo.iproyal.com:12321\n\n"
            "Password:\n\net-secret_country-et\n",
            encoding="utf-8",
        )
        entries = load_proxy_entries(path)
        ethiopia = proxy_entry_for_country("Ethiopia", entries)
        algeria = proxy_entry_for_country("Algeria", entries)
        self.assertEqual(ethiopia.username, "et-user")
        self.assertTrue(ethiopia.password.endswith("_country-et"))
        self.assertEqual(ethiopia.host, "geo.iproyal.com")
        self.assertEqual(ethiopia.port, 12321)
        self.assertEqual(algeria.username, "dz-user")
        self.assertTrue(algeria.password.endswith("_country-dz"))
        self.assertIsNone(algeria.host)
        self.assertIsNone(algeria.port)

    def test_missing_country_proxy_is_refused(self) -> None:
        path = Path(self.temp.name) / "proxy.txt"
        path.write_text(
            "username:\n\nuser1\n\nPassword:\n\nsecret_country-dz\n",
            encoding="utf-8",
        )
        entries = load_proxy_entries(path)
        with self.assertRaises(UserDeclined):
            credentials_for_country("Ethiopia", entries)
        with self.assertRaises(UserDeclined):
            require_proxies_for_queues(
                {"Ethiopia": [_customer(1, "Ethiopia")], "Algeria": []},
                entries,
            )

    def test_batch_size_never_exceeds_six(self) -> None:
        self.assertEqual(next_batch_size(0), 0)
        self.assertEqual(next_batch_size(3), 3)
        self.assertEqual(next_batch_size(5), 5)
        self.assertEqual(next_batch_size(6), 6)
        for remaining in (6, 8, 10, 25, 100):
            size = next_batch_size(remaining, _FixedRng(7))
            self.assertEqual(size, 6)
            self.assertLessEqual(size, remaining)
        huge = next_batch_size(40, _FixedRng(10))
        self.assertEqual(huge, 6)

    def test_rotation_order_is_ethiopia_then_algeria(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 13)]
        algeria = [_customer(100 + i, "Algeria") for i in range(1, 13)]
        batches = list(
            iter_country_batches(
                {"Ethiopia": ethiopia, "Algeria": algeria},
                rng=_FixedRng(5),
            )
        )
        countries = [item[0] for item in batches]
        self.assertEqual(
            countries,
            ["Ethiopia", "Algeria", "Ethiopia", "Algeria"],
        )
        self.assertEqual([item[1:3] for item in batches[:2]], [(0, 6), (0, 6)])
        self.assertEqual([item[1:3] for item in batches[2:4]], [(6, 12), (6, 12)])
        ids = [customer.customer_id for _c, _s, _e, batch in batches for customer in batch]
        self.assertEqual(len(ids), 24)
        self.assertEqual(len(set(ids)), 24)

    def test_exhausted_ethiopia_continues_algeria(self) -> None:
        algeria = [_customer(i, "Algeria") for i in range(1, 8)]
        batches = list(
            iter_country_batches(
                {"Ethiopia": [], "Algeria": algeria},
                rng=_FixedRng(5),
            )
        )
        self.assertEqual([item[0] for item in batches], ["Algeria", "Algeria"])
        self.assertEqual(batches[0][1:3], (0, 6))
        self.assertEqual(batches[1][1:3], (6, 7))

    def test_run_rotating_batches_switches_proxy_on_country_change(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 4)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 4)]
        switched: list[str] = []
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            on_country=switched.append,
            rng=_FixedRng(5),
        )
        self.assertEqual(switched, ["Ethiopia", "Algeria"])
        self.assertEqual(started, [1, 2, 3, 11, 12, 13])
        self.assertEqual(summary.successful, 6)
        self.assertEqual(len(summary.seen_ids), 6)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("Ethiopia 1-3 of 3", log)
        self.assertIn("Algeria 1-3 of 3", log)
        self.assertNotIn("secret_country", log)
        self.assertNotIn("+251", log)

    def test_algeria_block_switches_to_ethiopia_then_algeria(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 9)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 5)]
        switched: list[str] = []
        started: list[int] = []
        blocked_message = "Verification request blocked by the website."

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            if customer.customer_id == 12:
                return STATUS_FAILED, blocked_message
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            on_country=switched.append,
            rng=_FixedRng(5),
        )
        self.assertEqual(started, [1, 2, 3, 4, 5, 6, 11, 12, 7, 8, 13, 14])
        self.assertEqual(switched, ["Ethiopia", "Algeria", "Ethiopia", "Algeria"])
        self.assertEqual(summary.successful, 11)
        self.assertEqual(summary.failed, 1)
        self.assertEqual(len(summary.seen_ids), 12)
        self.assertEqual(started.count(12), 1)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn(
            "Algeria verification blocked. Switching to Ethiopia proxy and Edge.",
            log,
        )
        self.assertNotIn("secret_country", log)
        self.assertNotIn("+213", log)

    def test_ethiopia_block_switches_to_algeria(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 4)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 4)]
        switched: list[str] = []
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            if customer.customer_id == 2:
                return STATUS_FAILED, "Verification request blocked by the website."
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            on_country=switched.append,
            rng=_FixedRng(5),
        )
        self.assertEqual(started[0:2], [1, 2])
        self.assertEqual(started[2:5], [11, 12, 13])
        self.assertIn(3, started)
        self.assertEqual(started.index(3), 5)
        self.assertEqual(switched[:3], ["Ethiopia", "Algeria", "Ethiopia"])
        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.successful, 5)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn(
            "Ethiopia verification blocked. Switching to Algeria proxy and Google Chrome.",
            log,
        )

    def test_blocked_customer_is_not_retried_on_same_proxy(self) -> None:
        ethiopia = [_customer(1, "Ethiopia")]
        algeria = [_customer(11, "Algeria"), _customer(12, "Algeria")]
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            if customer.customer_id == 11:
                return STATUS_FAILED, "Verification request blocked by the website."
            return STATUS_SUCCESS, "ok"

        run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        self.assertEqual(started.count(11), 1)
        self.assertEqual(started, [1, 11, 12])

    def test_batches_cycle_chrome_firefox_edge(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 9)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 5)]
        used: list[str] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            used.append(active_browser())
            return STATUS_SUCCESS, "ok"

        run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        self.assertEqual(used[:6], ["firefox"] * 6)
        self.assertEqual(used[6:10], ["chrome"] * 4)
        self.assertEqual(used[10:], ["edge"] * 2)

    def test_block_changes_proxy_and_browser(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 9)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 5)]
        used: list[str] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            used.append(active_browser())
            if customer.customer_id == 12:
                return STATUS_FAILED, "Verification request blocked by the website."
            return STATUS_SUCCESS, "ok"

        run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        self.assertEqual(used[:6], ["firefox"] * 6)
        self.assertEqual(used[6:8], ["chrome", "chrome"])
        self.assertEqual(used[8:10], ["edge"] * 2)
        self.assertEqual(used[10:], ["firefox", "firefox"])
        self.assertEqual(next_rotation_browser("edge"), "firefox")
        self.assertEqual(next_rotation_browser("firefox"), "chrome")
        self.assertEqual(next_rotation_browser("chrome"), "edge")

    def test_block_does_not_write_fact_for_other_failed_phones(self) -> None:
        ethiopia = [_customer(i, "Ethiopia") for i in range(1, 4)]
        algeria = [_customer(10 + i, "Algeria") for i in range(1, 4)]
        recorded: list[tuple[int, str]] = []
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            if customer.customer_id == 1 and started.count(1) == 1:
                return STATUS_FAILED, "Customer failed. TikTok did not show that a code was sent."
            if customer.customer_id == 2:
                return STATUS_FAILED, "Verification request blocked by the website."
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        self.assertEqual(recorded.count((2, STATUS_FAILED)), 1)
        self.assertNotIn((1, STATUS_FAILED), recorded)
        self.assertGreaterEqual(started.count(1), 2)
        self.assertIn(3, started)
        self.assertEqual(summary.failed, 1)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("FactLogin Fail was not written", log)

    def test_browser_did_not_start_is_not_fact_login_fail(self) -> None:
        ethiopia = [_customer(1, "Ethiopia")]
        algeria = [_customer(11, "Algeria")]
        recorded: list[tuple[int, str]] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            if customer.customer_id == 1:
                return STATUS_FAILED, "Customer failed. Browser did not start."
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        self.assertNotIn((1, STATUS_FAILED), recorded)
        self.assertIn((11, STATUS_SUCCESS), recorded)
        self.assertEqual(summary.failed, 0)
        self.assertFalse(send_code_was_attempted("Customer failed. Browser did not start."))
        self.assertTrue(
            send_code_was_attempted("Customer failed. TikTok did not show that a code was sent.")
        )
        self.assertTrue(
            send_code_was_attempted("Verification request blocked by the website.")
        )

    def test_unknown_send_switches_firefox_then_chrome_then_edge(self) -> None:
        ethiopia = [_customer(1, "Ethiopia"), _customer(2, "Ethiopia")]
        algeria = [_customer(11, "Algeria")]
        used: list[str] = []
        started: list[int] = []
        recorded: list[tuple[int, str]] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            used.append(active_browser())
            if customer.customer_id == 1 and started.count(1) < 3:
                return STATUS_FAILED, "Unknown error requiring investigation."
            return STATUS_SUCCESS, "ok"

        summary = run_rotating_batches(
            {"Ethiopia": ethiopia, "Algeria": algeria},
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
            rng=_FixedRng(5),
        )
        browsers_for_one = [browser for index, browser in enumerate(used) if started[index] == 1]
        self.assertEqual(browsers_for_one, ["firefox", "chrome", "edge"])
        self.assertTrue(is_unknown_send_error("Unknown error requiring investigation."))
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("Unknown Send code result. Switching to Google Chrome.", log)
        self.assertIn("Unknown Send code result. Switching to Edge.", log)
        self.assertIn((1, STATUS_SUCCESS), recorded)
        self.assertNotIn((1, STATUS_FAILED), recorded)
        self.assertEqual(summary.failed, 0)

    def test_site_block_helper_and_other_country(self) -> None:
        self.assertTrue(
            is_verification_blocked("Verification request blocked by the website.")
        )
        self.assertTrue(
            is_verification_blocked("Request temporarily blocked by the website.")
        )
        self.assertFalse(is_verification_blocked("Form validation error."))
        self.assertEqual(other_rotation_country("Algeria"), "Ethiopia")
        self.assertEqual(other_rotation_country("Ethiopia"), "Algeria")
        self.assertIsNone(active_proxy_country(None))

    def test_desktop_proxy_uses_country_credentials(self) -> None:
        from assistant.desktop import (
            fill_proxy_dialog_if_shown,
            run_desktop_workflow,
            start_firefox_local_proxy,
        )

        workflow_src = inspect.getsource(run_desktop_workflow)
        self.assertIn("active_proxy_country", workflow_src)
        self.assertIn("open_chromium_at_signup_url", workflow_src)
        self.assertIn("browser", workflow_src)
        start_src = inspect.getsource(start_firefox_local_proxy)
        self.assertIn("The browser will not be asked for a proxy password", start_src)
        self.assertIn("proxy_entry_for_country", start_src)
        self.assertIn("upstream_host", start_src)
        self.assertIn("country", start_src)
        self.assertNotIn("input(", start_src)
        dialog_src = inspect.getsource(fill_proxy_dialog_if_shown)
        self.assertIn("credentials_for_country", dialog_src)
        from assistant.local_proxy import start_local_proxy

        proxy_src = inspect.getsource(start_local_proxy)
        self.assertIn("upstream_host", proxy_src)
        self.assertIn("upstream_port", proxy_src)


if __name__ == "__main__":
    unittest.main()
