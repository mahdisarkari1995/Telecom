from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.batch import (
    MAX_FAIL_RETRIES,
    STATUS_FAILED,
    STATUS_SUCCESS,
    dedupe_customers,
    run_batch,
)
from assistant.execution import BROWSER_ASSISTANT, HTTP_LAB
from assistant.http_prelude import run_http_prelude
from assistant.customer import SignupDetails, choose_start_count, prompt_customer_action
from assistant.reporting import Reporter
from assistant.verification import wait_for_operator_send


def _customer(customer_id: int, name: str = "Test") -> SignupDetails:
    return SignupDetails(
        customer_id=customer_id,
        full_name=name,
        gender="",
        month_index=4,
        month_name="April",
        day=22,
        year=1996,
        country="Tunisia",
        calling_code="216",
        national_number="12345678",
        full_phone="+21612345678",
    )


class BatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.reporter = Reporter(log_path=Path(self.temp.name) / "status.log")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_dedupe_keeps_first_customer_id(self) -> None:
        first = _customer(5001, "One")
        duplicate = _customer(5001, "Copy")
        unique = dedupe_customers([first, duplicate, _customer(5002)])
        self.assertEqual([item.customer_id for item in unique], [5001, 5002])
        self.assertEqual(unique[0].full_name, "One")

    def test_prompt_skip_and_quit(self) -> None:
        self.assertEqual(prompt_customer_action(lambda _prompt: "skip"), "skip")
        self.assertEqual(prompt_customer_action(lambda _prompt: "q"), "quit")
        self.assertEqual(prompt_customer_action(lambda _prompt: ""), "continue")

    def test_choose_start_count_uses_the_number_typed_in(self) -> None:
        from assistant.customer import UserDeclined

        pool = [_customer(i) for i in range(1, 6)]
        started = choose_start_count(pool, "Algeria", "TikTok", lambda _prompt: "3")
        self.assertEqual([item.customer_id for item in started], [1, 2, 3])
        answers = iter(["0", "9", "2"])
        started = choose_start_count(pool, "Algeria", "TikTok", lambda _prompt: next(answers))
        self.assertEqual([item.customer_id for item in started], [1, 2])
        with self.assertRaises(UserDeclined):
            choose_start_count(pool, "Algeria", "TikTok", lambda _prompt: "n")

    def test_sequential_skip_fail_success_and_summary(self) -> None:
        answers = iter(["skip", "y", "y"])
        results = {
            5002: (STATUS_FAILED, "Customer failed."),
            5003: (STATUS_SUCCESS, "TikTok showed that a verification code was sent."),
        }
        recorded: list[tuple[int, str]] = []
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return results[customer.customer_id]

        def after(customer: SignupDetails, status: str, _message: str) -> None:
            recorded.append((customer.customer_id, status))

        summary = run_batch(
            [_customer(5001), _customer(5002), _customer(5003), _customer(5001)],
            run_customer=run_customer,
            after_customer=after,
            reporter=self.reporter,
            input_func=lambda _prompt: next(answers),
            automatic=False,
        )
        self.assertEqual(started, [5002, 5003, 5002, 5002, 5002])
        self.assertEqual(summary.eligible, 3)
        self.assertEqual(summary.skipped, 1)
        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.successful, 1)
        self.assertEqual(summary.processed, 2)
        self.assertEqual(recorded, [(5003, STATUS_SUCCESS), (5002, STATUS_FAILED)])

    def test_quit_skips_remaining_without_starting_them(self) -> None:
        answers = iter(["y", "quit", "y"])
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return STATUS_SUCCESS, "ok"

        summary = run_batch(
            [_customer(1), _customer(2), _customer(3)],
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            input_func=lambda _prompt: next(answers),
            automatic=False,
        )
        self.assertEqual(started, [1])
        self.assertEqual(summary.successful, 1)
        self.assertEqual(summary.skipped, 2)
        self.assertTrue(summary.stopped)

    def test_automatic_runs_every_customer(self) -> None:
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return STATUS_SUCCESS, "ok"

        summary = run_batch(
            [_customer(1), _customer(2), _customer(3)],
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
        )
        self.assertEqual(started, [1, 2, 3])
        self.assertEqual(summary.successful, 3)
        self.assertEqual(summary.skipped, 0)

    def test_choose_browser_prefers_firefox(self) -> None:
        from assistant.browser import choose_browser_silently, rotation_browsers_from_dim

        self.assertEqual(choose_browser_silently(["Chrome", "Firefox", "Edge"]), "firefox")
        self.assertEqual(
            rotation_browsers_from_dim(["Edge", "Google Chrome", "Firefox"]),
            ("firefox", "chrome", "edge"),
        )

    def test_desktop_opens_signup_before_proxy(self) -> None:
        import inspect
        from assistant.desktop import run_desktop_workflow

        source = inspect.getsource(run_desktop_workflow)
        local = source.find("start_firefox_local_proxy")
        signup = source.find("open_firefox_at_signup_url")
        proxy = source.find("fill_proxy_dialog_if_shown")
        self.assertGreater(local, -1)
        self.assertGreater(signup, local)
        self.assertGreater(proxy, signup)

    def test_firefox_launch_uses_temp_profile_and_no_remote(self) -> None:
        import inspect
        from assistant.desktop import close_firefox, launch_firefox_at_signup

        source = inspect.getsource(launch_firefox_at_signup)
        self.assertIn("-no-remote", source)
        self.assertIn("-profile", source)
        self.assertIn("SIGNUP_URL", source)
        self.assertIn("_popen_browser", source)
        self.assertNotIn("-private-window", source)
        self.assertNotIn("-new-window", source)
        self.assertNotIn("-kiosk", source)
        from assistant.desktop import _popen_browser

        popen_src = inspect.getsource(_popen_browser)
        self.assertIn("STARTF_USESHOWWINDOW", popen_src)
        self.assertIn("wShowWindow", popen_src)
        self.assertIn("CREATE_NEW_PROCESS_GROUP", popen_src)
        self.assertIn("DETACHED_PROCESS", popen_src)
        close_src = inspect.getsource(close_firefox)
        self.assertIn("stop_firefox_local_proxy", close_src)
        self.assertNotIn("%{F4}", close_src)
        self.assertIn("_close_window_hwnd", close_src)

    def test_prompt_run_asks_excel_import_before_country(self) -> None:
        import inspect
        from assistant.main import prompt_run

        source = inspect.getsource(prompt_run)
        self.assertIn("prompt_excel_import", source)
        self.assertIn("ROTATION_COUNTRIES", source)
        self.assertIn("rotation_browsers_from_dim", source)
        self.assertNotIn("choose_browser_silently", source)
        self.assertIn("require_proxies_for_queues", source)
        self.assertNotIn("choose_start_count", source)
        self.assertLess(source.find("prompt_excel_import"), source.find("choose_from_list"))
        self.assertLess(source.find("prompt_excel_import"), source.find("load_choice_lists"))
        self.assertIn("Ethiopia", source)
        self.assertIn("Algeria", source)

    def test_firefox_opens_fullscreen(self) -> None:
        import inspect
        from assistant.desktop import make_firefox_fullscreen, open_firefox_at_signup_url

        open_src = inspect.getsource(open_firefox_at_signup_url)
        self.assertIn("make_firefox_fullscreen", open_src)
        fullscreen = inspect.getsource(make_firefox_fullscreen)
        self.assertIn("{F11}", fullscreen)
        self.assertIn("maximize_firefox_window", fullscreen)
        self.assertIn("window_is_fullscreen", fullscreen)

        class Window:
            handle = 42

            def set_focus(self) -> None:
                return None

        with (
            patch("assistant.desktop.maximize_firefox_window") as maximize,
            patch("assistant.desktop.send_keys") as keys,
            patch("assistant.desktop.pause_ms"),
            patch("assistant.desktop.window_is_fullscreen", return_value=False),
        ):
            make_firefox_fullscreen(Window())
        maximize.assert_called_once()
        keys.assert_called_once_with("{F11}")

        with (
            patch("assistant.desktop.maximize_firefox_window"),
            patch("assistant.desktop.send_keys") as keys_again,
            patch("assistant.desktop.pause_ms"),
            patch("assistant.desktop.window_is_fullscreen", return_value=True),
        ):
            make_firefox_fullscreen(Window())
        keys_again.assert_not_called()

    def test_private_session_clicks_continue_and_does_not_type_url(self) -> None:
        import inspect
        from assistant.desktop import dismiss_private_session_message, open_firefox_at_signup_url

        open_source = inspect.getsource(open_firefox_at_signup_url)
        self.assertIn("dismiss_private_session_message", open_source)
        self.assertNotIn("open_signup_url", open_source)
        self.assertNotIn("write_signup_url", open_source)
        continue_src = inspect.getsource(dismiss_private_session_message)
        self.assertIn("click_control", continue_src)
        self.assertIn("find_welcome_continue_button", continue_src)
        self.assertNotIn("signup_url_written", continue_src)
        self.assertNotIn("time.sleep", continue_src)
        self.assertIn("immediate=True", open_source)
        self.assertIn("Welcome Continue", continue_src)

    def test_desktop_logs_the_requested_step_order(self) -> None:
        import inspect
        from assistant.desktop import (
            close_firefox,
            fill_signup_form,
            open_firefox_at_signup_url,
            request_verification_code,
            run_desktop_workflow,
            start_firefox_local_proxy,
        )

        workflow = inspect.getsource(run_desktop_workflow)
        self.assertNotIn("wait 10 second", workflow)
        self.assertNotIn("TikTok signup opened.", workflow)
        self.assertNotIn("Phone signup form opened.", workflow)
        proxy_src = inspect.getsource(start_firefox_local_proxy)
        self.assertIn("Local proxy started at", proxy_src)
        self.assertIn("The browser will not be asked for a proxy password", proxy_src)
        open_src = inspect.getsource(open_firefox_at_signup_url)
        self.assertIn("Firefox opened at", open_src)
        fill = inspect.getsource(fill_signup_form)
        self.assertIn("reporter.step(\n        2,", fill)
        send = inspect.getsource(request_verification_code)
        self.assertIn('reporter.step(3, "Sending the verification code.")', send)
        self.assertIn("reporter.step(\n        3,", send)
        self.assertIn('reporter.step(4, "Verification code requested successfully.")', send)
        close = inspect.getsource(close_firefox)
        self.assertIn('reporter.step(5, "Browser closed.")', close)
        self.assertIn("_browser_closed_logged", close)

    def test_local_proxy_injects_auth_without_console_prompt(self) -> None:
        import inspect
        from assistant import local_proxy
        from assistant.local_proxy import authorized_proxy_request, write_temp_profile

        source = inspect.getsource(local_proxy)
        self.assertNotIn("input(", source)
        self.assertNotIn("getpass", source)
        self.assertIn("Proxy-Authorization", source)
        connect = authorized_proxy_request(
            b"CONNECT www.tiktok.com:443 HTTP/1.1\r\nHost: www.tiktok.com:443",
            "token",
        )
        self.assertIn(b"Proxy-Authorization: Basic token", connect)
        self.assertNotIn(b"input", connect)
        http = authorized_proxy_request(
            b"GET http://example.com/ HTTP/1.1\r\nProxy-Authorization: Basic old",
            "token",
        )
        self.assertEqual(http.count(b"Proxy-Authorization: Basic token"), 1)
        self.assertNotIn(b"Basic old", http)
        profile = write_temp_profile(18080, Path(self.temp.name) / "firefox-iproyal-profile")
        prefs = (profile / "user.js").read_text(encoding="utf-8")
        self.assertIn("127.0.0.1", prefs)
        self.assertIn("18080", prefs)
        self.assertNotIn("password", prefs.lower())
        self.assertIn("firefox-settings-attachments.cdn.mozilla.net", prefs)
        self.assertIn("safebrowsing.googleapis.com", prefs)
        self.assertIn("artifacts", str(local_proxy.FIREFOX_PROFILE_DIR))
        self.assertIn("firefox-iproyal-profile", str(local_proxy.FIREFOX_PROFILE_DIR))
        self.assertNotIn("mkdtemp", inspect.getsource(local_proxy.write_temp_profile))
        self.assertNotIn("rmtree", inspect.getsource(local_proxy.FirefoxLocalProxySession.stop))
        self.assertIn("app.update.enabled", prefs)
        self.assertIn("browser.safebrowsing.malware.enabled", prefs)
        self.assertIn("network.prefetch-next", prefs)
        self.assertNotIn("Proxy-Authorization", prefs)
        from assistant.local_proxy import (
            chromium_proxy_bypass_list,
            is_blocked_proxy_host,
            request_target_host,
        )

        self.assertFalse(is_blocked_proxy_host("www.tiktok.com"))
        self.assertFalse(
            is_blocked_proxy_host(
                "sf16-website-login.neutral.tiktokcdn-eu.com"
            )
        )
        self.assertFalse(is_blocked_proxy_host("mssdk16-normal-useastred.tiktokw.eu"))
        self.assertTrue(is_blocked_proxy_host("v16-webapp-prime.us.tiktokcdn.com"))
        self.assertTrue(is_blocked_proxy_host("doubleclick.net"))
        self.assertEqual(
            request_target_host(b"CONNECT www.tiktok.com:443 HTTP/1.1\r\n"),
            "www.tiktok.com",
        )
        bypass = chromium_proxy_bypass_list()
        self.assertIn("safebrowsing.googleapis.com", bypass)
        self.assertIn("*.gvt1.com", bypass)
        self.assertNotIn("tiktok.com", bypass)

    def test_birthday_and_send_code_use_mouse(self) -> None:
        import inspect
        from assistant.desktop import request_verification_code, select_combo_value

        birthday = inspect.getsource(select_combo_value)
        send = inspect.getsource(request_verification_code)
        self.assertIn("open_birthday_list", birthday)
        self.assertIn("find_visible_option", birthday)
        self.assertIn("wheel_at", birthday)
        self.assertIn("click_control", send)
        self.assertIn("SEND_CODE_RESULT_WAIT_S", send)
        self.assertNotIn("activate_without_mouse", birthday)
        self.assertNotIn("activate_without_mouse", send)

    def test_send_code_waits_ten_seconds_for_slow_proxy(self) -> None:
        import inspect
        from assistant.desktop import SEND_CODE_RESULT_WAIT_S, request_verification_code

        source = inspect.getsource(request_verification_code)
        self.assertEqual(SEND_CODE_RESULT_WAIT_S, 15)
        click_at = source.find("click_control(button)")
        wait_at = source.find("SEND_CODE_RESULT_WAIT_S")
        classify_at = source.find("classify_send_response")
        self.assertGreater(click_at, -1)
        self.assertGreater(wait_at, click_at)
        self.assertGreater(classify_at, wait_at)

    def test_firefox_uses_taskbar_desktop_workflow(self) -> None:
        from assistant.main import run_one_customer

        customer = _customer(5001)
        with (
            patch("assistant.desktop.run_desktop_workflow", return_value=(STATUS_SUCCESS, "ok")) as desktop,
            patch("assistant.desktop.close_firefox"),
        ):
            status, message = run_one_customer(customer, "firefox", False, self.reporter)
        self.assertEqual(status, STATUS_SUCCESS)
        self.assertEqual(message, "ok")
        desktop.assert_called_once()
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn(BROWSER_ASSISTANT, log)
        self.assertIn("local-proxy Firefox", log)
        self.assertNotIn("Playwright", log)
        self.assertNotIn("Selenium", log)

    def test_chrome_uses_desktop_workflow_not_playwright(self) -> None:
        import inspect
        from assistant.main import run_one_customer

        customer = _customer(5001)
        with (
            patch("assistant.desktop.run_desktop_workflow", return_value=(STATUS_SUCCESS, "ok")) as desktop,
            patch("assistant.desktop.close_firefox"),
            patch("assistant.main.launch_browser") as launch,
            patch("assistant.main.run_workflow") as workflow,
        ):
            status, message = run_one_customer(customer, "chrome", False, self.reporter)
        self.assertEqual(status, STATUS_SUCCESS)
        self.assertEqual(message, "ok")
        desktop.assert_called_once()
        self.assertEqual(desktop.call_args.kwargs["browser"], "chrome")
        launch.assert_not_called()
        workflow.assert_not_called()
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("local-proxy Google Chrome", log)
        self.assertNotIn("Playwright", log)
        source = inspect.getsource(run_one_customer)
        self.assertIn('browser_name in ("firefox", "chrome", "edge")', source)
        self.assertIn("browser=browser_name", source)

    def test_chrome_launch_uses_local_proxy_and_signup_url(self) -> None:
        import inspect
        from assistant.desktop import (
            CHROME_PROFILE_DIR,
            EDGE_PROFILE_DIR,
            launch_chromium_at_signup,
            open_birthday_list,
            open_chromium_at_signup_url,
            request_verification_code,
            select_combo_value,
        )

        source = inspect.getsource(launch_chromium_at_signup)
        self.assertIn("--proxy-server=http://127.0.0.1", source)
        self.assertIn("SIGNUP_URL", source)
        self.assertIn("--user-data-dir", source)
        self.assertIn("CHROME_PROFILE_DIR", source)
        self.assertIn("EDGE_PROFILE_DIR", source)
        self.assertIn("--start-maximized", source)
        self.assertIn("--proxy-bypass-list", source)
        self.assertIn("chromium_proxy_bypass_list", source)
        self.assertIn("--disable-background-networking", source)
        self.assertIn("--disable-component-update", source)
        self.assertIn("--disable-extensions", source)
        self.assertNotIn("-no-remote", source)
        self.assertNotIn("-private-window", source)
        self.assertNotIn("password=", source.lower())
        self.assertIn("chrome-iproyal-profile", str(CHROME_PROFILE_DIR))
        self.assertIn("edge-iproyal-profile", str(EDGE_PROFILE_DIR))
        open_src = inspect.getsource(open_chromium_at_signup_url)
        self.assertIn("make_firefox_fullscreen", open_src)
        self.assertIn("SIGNUP_URL", open_src)
        self.assertNotIn("write_signup_url", open_src)
        birthday = inspect.getsource(select_combo_value)
        self.assertIn("open_birthday_list", birthday)
        self.assertIn("mouse_click_combo", inspect.getsource(open_birthday_list))
        self.assertIn("click_control", inspect.getsource(request_verification_code))

    def test_edge_uses_desktop_workflow(self) -> None:
        from assistant.main import run_one_customer

        customer = _customer(5001)
        with (
            patch("assistant.desktop.run_desktop_workflow", return_value=(STATUS_SUCCESS, "ok")) as desktop,
            patch("assistant.desktop.close_firefox"),
            patch("assistant.main.launch_browser") as launch,
        ):
            run_one_customer(customer, "edge", False, self.reporter)
        self.assertEqual(desktop.call_args.kwargs["browser"], "edge")
        launch.assert_not_called()

    def test_birthday_combos_scan_buttons_if_needed(self) -> None:
        import inspect
        from assistant.desktop import birthday_combos

        source = inspect.getsource(birthday_combos)
        self.assertIn("ComboBox", source)
        self.assertIn("Button", source)
        self.assertIn("_match_birthday_controls", source)

    def test_mouse_click_locator_moves_os_mouse(self) -> None:
        from assistant.browser import mouse_click_locator

        page = MagicMock()
        page.viewport_size = {"width": 1280, "height": 900}
        page.evaluate.return_value = {"x": 50, "y": 80}
        locator = MagicMock()
        locator.is_visible.return_value = True
        locator.bounding_box.return_value = {"x": 100, "y": 200, "width": 40, "height": 20}
        with (
            patch("pywinauto.mouse.move") as move,
            patch("pywinauto.mouse.click") as click,
        ):
            self.assertTrue(mouse_click_locator(page, locator))
        move.assert_called()
        click.assert_called()
        page.mouse.move.assert_not_called()
        page.mouse.click.assert_not_called()
        locator.click.assert_not_called()

    def test_send_code_and_birthday_use_mouse_not_locator_click(self) -> None:
        import inspect
        from assistant.steps import _click_named_option, _click_once, request_verification_code

        send = inspect.getsource(request_verification_code)
        self.assertIn("mouse_click_locator", send)
        self.assertNotIn("button.click()", send)
        self.assertNotIn("locator.click", inspect.getsource(_click_once))
        self.assertNotIn("el.click", inspect.getsource(_click_named_option))
        self.assertIn("mouse_click_locator", inspect.getsource(_click_named_option))

    def test_tiktok_signup_open_uses_title_without_form_scan(self) -> None:
        from assistant.desktop import tiktok_signup_open

        with (
            patch("assistant.desktop.tiktok_timeout_page", return_value=False),
            patch("assistant.desktop.window_title", return_value="Sign up | TikTok"),
            patch("assistant.desktop.phone_form_visible") as form,
        ):
            self.assertTrue(tiktok_signup_open(object()))
        form.assert_not_called()

    def test_phone_form_visible_scans_comboboxes_once(self) -> None:
        from assistant.desktop import phone_form_visible

        class Combo:
            def __init__(self, name: str) -> None:
                self.element_info = type("Info", (), {"name": name, "automation_id": ""})()

            def window_text(self) -> str:
                return ""

        class Window:
            def descendants(self, **kwargs):
                self.kwargs = kwargs
                return [Combo("Month"), Combo("Day"), Combo("Year")]

        window = Window()
        self.assertTrue(phone_form_visible(window))
        self.assertEqual(window.kwargs, {"control_type": "ComboBox"})

    def test_desktop_waits_for_combos_not_title(self) -> None:
        import inspect
        from assistant.desktop import (
            country_matches,
            fill_signup_form,
            request_verification_code,
            run_desktop_workflow,
        )

        workflow = inspect.getsource(run_desktop_workflow)
        self.assertNotIn("wait_for_tiktok", workflow)
        self.assertNotIn("tiktok_signup_open", workflow)
        self.assertIn("wait_for_phone_form", workflow)
        self.assertIn("if _firefox_proxy_session is None", workflow)
        self.assertNotIn("guard(window, reporter, 1", workflow)
        self.assertIn("guard(window, reporter, 3", inspect.getsource(request_verification_code))
        fill = inspect.getsource(fill_signup_form)
        self.assertIn("fill_phone_number", fill)
        self.assertNotIn("named_control", fill)
        self.assertNotIn("birthday_values_visible", fill)
        country = inspect.getsource(country_matches)
        self.assertIn("country_code_button", country)
        self.assertNotIn("safe_descendants", country)

    def test_birthday_values_visible_uses_combobox_labels(self) -> None:
        from assistant.desktop import birthday_values_visible
        from assistant.customer import SignupDetails

        class Combo:
            def __init__(self, name: str) -> None:
                self.element_info = type("Info", (), {"name": name, "automation_id": ""})()

            def window_text(self) -> str:
                return ""

            def children(self):
                return []

        class Window:
            def descendants(self, **kwargs):
                self.kwargs = kwargs
                return [Combo("April"), Combo("22"), Combo("1996")]

        customer = SignupDetails(
            customer_id=1,
            full_name="Test",
            gender="",
            month_index=4,
            month_name="April",
            day=22,
            year=1996,
            country="Tunisia",
            calling_code="216",
            national_number="12345678",
            full_phone="+21612345678",
        )
        window = Window()
        self.assertTrue(birthday_values_visible(window, customer))
        self.assertEqual(window.kwargs, {"control_type": "ComboBox"})

    def test_country_matches_scans_buttons_only(self) -> None:
        from assistant.desktop import country_matches

        class Button:
            def __init__(self, name: str) -> None:
                self.element_info = type("Info", (), {"name": name, "automation_id": ""})()

            def window_text(self) -> str:
                return ""

        class Window:
            def descendants(self, **kwargs):
                self.kwargs = kwargs
                return [Button("Phone country code +216")]

        window = Window()
        self.assertTrue(country_matches(window, "216"))
        self.assertEqual(window.kwargs, {"control_type": "Button"})
        self.assertFalse(country_matches(window, "213"))

    def test_birthday_combo_is_opened_with_the_mouse(self) -> None:
        import inspect
        from assistant.desktop import by_auto_id, mouse_click_combo, select_combo_value

        select = inspect.getsource(select_combo_value)
        self.assertIn("open_birthday_list", select)
        self.assertIn("find_visible_option", select)
        self.assertIn("hover_open_dropdown", select)
        self.assertIn("wheel_at", select)
        self.assertNotIn("expand_combo", select)
        from assistant.desktop import open_birthday_list

        self.assertIn("mouse_click_combo", inspect.getsource(open_birthday_list))
        self.assertIn("pywinauto.mouse", inspect.getsource(mouse_click_combo))
        lookup = inspect.getsource(by_auto_id)
        self.assertNotIn("safe_descendants", lookup)
        from assistant.desktop import list_items, wait_for_options_list

        self.assertIn("ListItem", inspect.getsource(list_items))
        self.assertIn("typed_options_list", inspect.getsource(wait_for_options_list))

    def test_mouse_click_combo_moves_then_clicks(self) -> None:
        from assistant.desktop import mouse_click_combo

        class Combo:
            def rectangle(self):
                class Box:
                    left = 100
                    top = 200
                    right = 180
                    bottom = 240

                return Box()

            def descendants(self):
                return []

            def children(self):
                return []

        with (
            patch("pywinauto.mouse.move") as move,
            patch("pywinauto.mouse.click") as click,
            patch("assistant.desktop.pause_ms"),
        ):
            mouse_click_combo(Combo())
        move.assert_called_once()
        click.assert_called_once()
        self.assertEqual(move.call_args.kwargs["coords"], (140, 220))
        self.assertEqual(click.call_args.kwargs["coords"], (140, 220))

    def test_hover_open_dropdown_moves_below_the_combo(self) -> None:
        from assistant.desktop import hover_open_dropdown

        class Combo:
            def rectangle(self):
                class Box:
                    left = 100
                    top = 200
                    right = 180
                    bottom = 240

                return Box()

        with (
            patch("pywinauto.mouse.move") as move,
            patch("assistant.desktop.work_area_bottom", return_value=1080),
            patch("assistant.desktop.hover_visible_option"),
        ):
            viewport, point = hover_open_dropdown(Combo(), None, None)
        self.assertIsNotNone(point)
        self.assertGreater(point[1], 240)
        move.assert_called()
        self.assertEqual(move.call_args.kwargs["coords"], point)
        self.assertGreater(viewport[1], 200)

    def test_wheel_stops_when_birthday_value_is_already_visible(self) -> None:
        from assistant.desktop import wheel_direction, wheel_notches

        self.assertEqual(wheel_direction("month", "June", ["May", "June", "July"]), 0)
        self.assertEqual(wheel_direction("month", "June", ["January", "February", "March"]), -1)
        self.assertEqual(wheel_direction("month", "March", ["May", "June", "July"]), 1)
        self.assertEqual(wheel_direction("year", "1992", ["1994", "1993", "1992"]), 0)
        self.assertEqual(wheel_direction("year", "1992", ["2005", "2004", "2003"]), -1)
        self.assertEqual(wheel_direction("year", "2009", ["1994", "1993", "1992"]), 1)
        self.assertEqual(wheel_direction("day", "4", ["3", "4", "5"]), 0)
        self.assertLessEqual(wheel_notches("month", "June", ["January", "February"]), 6)
        self.assertLessEqual(wheel_notches("year", "1992", ["2024", "2023", "2022"]), 16)

    def test_visible_option_point_is_not_on_the_combo(self) -> None:
        from assistant.desktop import combo_covers_point, option_ready_to_click, visible_option_point

        class Box:
            def __init__(self, left, top, right, bottom) -> None:
                self.left = left
                self.top = top
                self.right = right
                self.bottom = bottom

        class Combo:
            def rectangle(self):
                return Box(100, 200, 180, 240)

        class Row:
            def __init__(self, top, bottom) -> None:
                self._box = Box(100, top, 180, bottom)

            def rectangle(self):
                return self._box

        viewport = (90, 240, 204, 640)
        combo = Combo()
        with patch("assistant.desktop.work_area_bottom", return_value=1080):
            self.assertIsNone(visible_option_point(Row(210, 238), viewport, combo))
            self.assertTrue(combo_covers_point(combo, (140, 220)))
            ready = Row(260, 300)
            self.assertEqual(visible_option_point(ready, viewport, combo), (140, 280))
            self.assertTrue(option_ready_to_click(ready, viewport, combo))
            sliver = Row(628, 644)
            self.assertFalse(option_ready_to_click(sliver, viewport, combo))

    def test_select_combo_clicks_visible_row_and_does_not_scroll_away(self) -> None:
        import inspect
        from assistant.desktop import select_combo_value

        select = inspect.getsource(select_combo_value)
        self.assertIn("clicked_target", select)
        self.assertIn("option_ready_to_click", select)
        self.assertIn("options_list_open", select)
        click_at = select.find("click_option_in_viewport")
        continue_at = select.find("continue", click_at)
        wheel_at = select.find("wheel_at", click_at)
        self.assertGreater(click_at, -1)
        self.assertGreater(continue_at, click_at)
        self.assertGreater(wheel_at, continue_at)

    def test_find_phone_field_accepts_gecko_edit_that_is_not_visible(self) -> None:
        from assistant.desktop import find_phone_field, phone_field_point

        class Edit:
            def __init__(self, name: str) -> None:
                self.element_info = type("Info", (), {"name": name, "automation_id": ""})()

            def window_text(self) -> str:
                return ""

            def is_visible(self) -> bool:
                return False

            def rectangle(self):
                class Box:
                    left = 400
                    top = 300
                    right = 700
                    bottom = 350

                return Box()

            def children(self):
                return []

            def descendants(self):
                return []

        class Window:
            def descendants(self, **kwargs):
                if kwargs.get("control_type") == "Edit":
                    return [Edit("Phone number")]
                return []

        window = Window()
        field = find_phone_field(window)
        self.assertIsNotNone(field)
        self.assertEqual(phone_field_point(window, timeout=0), (550, 325))

    def test_phone_field_falls_back_right_of_country_button(self) -> None:
        from assistant.desktop import point_right_of_country

        class Button:
            def __init__(self) -> None:
                self.element_info = type(
                    "Info", (), {"name": "DZ +213", "automation_id": ""}
                )()

            def window_text(self) -> str:
                return ""

            def rectangle(self):
                class Box:
                    left = 200
                    top = 300
                    right = 320
                    bottom = 350

                return Box()

        class Window:
            def descendants(self, **kwargs):
                if kwargs.get("control_type") == "Button":
                    return [Button()]
                return []

        point = point_right_of_country(Window())
        self.assertEqual(point, (360, 325))

    def test_click_control_clicks_taskbar_firefox_button(self) -> None:
        from assistant.desktop import click_control

        class TaskbarButton:
            def rectangle(self):
                class Box:
                    left = 40
                    top = 1040
                    right = 120
                    bottom = 1078

                return Box()

            def expand(self):
                raise RuntimeError("taskbar buttons are not combos")

            def invoke(self):
                raise RuntimeError("use the mouse")

        with patch("pywinauto.mouse.click") as mouse_click:
            click_control(TaskbarButton())
        mouse_click.assert_called_once()
        coords = mouse_click.call_args.kwargs.get("coords") or mouse_click.call_args.args[0]
        self.assertEqual(coords[0], 80)

    def test_click_control_expands_firefox_combobox(self) -> None:
        from assistant.desktop import click_control

        class ComboBoxWrapper:
            def __init__(self) -> None:
                self.expanded = False

            def rectangle(self):
                raise RuntimeError("no size")

            def invoke(self):
                raise RuntimeError("no invoke")

            def expand(self):
                self.expanded = True

        combo = ComboBoxWrapper()
        click_control(combo)
        self.assertTrue(combo.expanded)

    def test_firefox_user_js_enables_proxy_autologin(self) -> None:
        from assistant.desktop import FIREFOX_PROXY_PREFS, default_profile_path_from_ini, write_firefox_user_prefs

        ini = "\n".join(
            [
                "[InstallABCDEF]",
                "Default=Profiles/abc.default-release",
                "[Profile0]",
                "Name=default-release",
                "IsRelative=1",
                "Path=Profiles/abc.default-release",
                "Default=1",
            ]
        )
        self.assertEqual(default_profile_path_from_ini(ini), "Profiles/abc.default-release")
        path = Path(self.temp.name) / "user.js"
        path.write_text('user_pref("browser.startup.homepage", "about:blank");\n', encoding="utf-8")
        write_firefox_user_prefs(path, FIREFOX_PROXY_PREFS)
        text = path.read_text(encoding="utf-8")
        self.assertIn('user_pref("browser.startup.homepage", "about:blank");', text)
        self.assertIn('user_pref("signon.autologin.proxy", true);', text)
        self.assertIn('user_pref("signon.rememberSignons", true);', text)
        write_firefox_user_prefs(path, FIREFOX_PROXY_PREFS)
        self.assertEqual(text.count('user_pref("signon.autologin.proxy", true);'), 1)

    def test_http_listing_fallback_is_refused(self) -> None:
        def run_customer(_customer: SignupDetails) -> tuple[str, str]:
            return "dry_run", "Listed over HTTP. Send code was not requested."

        with self.assertRaisesRegex(RuntimeError, "HTTP_LAB listing"):
            run_batch(
                [_customer(5001)],
                run_customer=run_customer,
                after_customer=lambda *_args: None,
                reporter=self.reporter,
                input_func=lambda _prompt: "y",
            )

    def test_assistant_module_does_not_import_http_lab(self) -> None:
        import assistant.main as assistant_main
        import inspect

        source = inspect.getsource(assistant_main)
        self.assertNotIn("traffic_replay_system", source)
        self.assertNotIn("Listed over HTTP", source)
        self.assertNotIn("run_http_batch", source)
        self.assertIn(BROWSER_ASSISTANT, source)
        self.assertIn("run_http_prelude", source)
        self.assertIn("run_desktop_workflow", source)
        self.assertNotIn("selenium", source.lower())

    def test_http_prelude_does_not_replace_browser(self) -> None:
        http_client = MagicMock()
        http_client.get_url.return_value = {"status_code": 200, "duration_ms": 1}
        mitm = MagicMock()
        fake = {
            "traffic_replay_system": MagicMock(),
            "traffic_replay_system.capture": MagicMock(),
            "traffic_replay_system.capture.http_client": http_client,
            "traffic_replay_system.capture.mitm_process": mitm,
        }
        with patch.dict(sys.modules, fake):
            run_http_prelude(self.reporter)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn(HTTP_LAB, log)
        self.assertIn(BROWSER_ASSISTANT, log)
        self.assertNotIn("Listed over HTTP", log)

    def test_continue_after_runner_error(self) -> None:
        answers = iter(["y", "y"])

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            if customer.customer_id == 1:
                raise RuntimeError("boom")
            return STATUS_SUCCESS, "ok"

        summary = run_batch(
            [_customer(1), _customer(2)],
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
            input_func=lambda _prompt: next(answers),
        )
        self.assertEqual(summary.failed, 1)
        self.assertEqual(summary.successful, 1)

    def test_success_is_not_retried(self) -> None:
        started: list[int] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return STATUS_SUCCESS, "ok"

        summary = run_batch(
            [_customer(7)],
            run_customer=run_customer,
            after_customer=lambda *_args: None,
            reporter=self.reporter,
        )
        self.assertEqual(started, [7])
        self.assertEqual(summary.successful, 1)
        self.assertEqual(summary.failed, 0)

    def test_failed_customers_retry_three_times_then_record_fail(self) -> None:
        started: list[int] = []
        recorded: list[tuple[int, str]] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            started.append(customer.customer_id)
            return STATUS_FAILED, "Customer failed."

        summary = run_batch(
            [_customer(5001), _customer(5002)],
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
        )
        self.assertEqual(started, [5001, 5002, 5001, 5001, 5001, 5002, 5002, 5002])
        self.assertEqual(summary.failed, 2)
        self.assertEqual(summary.successful, 0)
        self.assertEqual(recorded, [(5001, STATUS_FAILED), (5002, STATUS_FAILED)])
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("Retrying 2 failed customers up to 3 times.", log)
        self.assertIn(f"Retry {MAX_FAIL_RETRIES} of {MAX_FAIL_RETRIES} for CustomerId 5002.", log)

    def test_failed_customer_records_success_if_a_retry_works(self) -> None:
        attempts = {5001: 0}
        recorded: list[tuple[int, str]] = []

        def run_customer(customer: SignupDetails) -> tuple[str, str]:
            attempts[customer.customer_id] = attempts.get(customer.customer_id, 0) + 1
            if attempts[customer.customer_id] < 3:
                return STATUS_FAILED, "Customer failed."
            return STATUS_SUCCESS, "TikTok showed that a verification code was sent."

        summary = run_batch(
            [_customer(5001)],
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
        )
        self.assertEqual(attempts[5001], 3)
        self.assertEqual(summary.successful, 1)
        self.assertEqual(summary.failed, 0)
        self.assertEqual(recorded, [(5001, STATUS_SUCCESS)])

    def test_browser_did_not_start_does_not_record_factlogin(self) -> None:
        recorded: list[tuple[int, str]] = []

        def run_customer(_customer: SignupDetails) -> tuple[str, str]:
            return STATUS_FAILED, "Customer failed. Browser did not start."

        summary = run_batch(
            [_customer(5001)],
            run_customer=run_customer,
            after_customer=lambda customer, status, _message: recorded.append(
                (customer.customer_id, status)
            ),
            reporter=self.reporter,
        )
        self.assertEqual(recorded, [])
        self.assertEqual(summary.failed, 0)
        self.assertEqual(summary.skipped, 1)
        log = Path(self.temp.name).joinpath("status.log").read_text(encoding="utf-8")
        self.assertIn("FactLogin was not written", log)

    def test_fact_login_fail_updates_sendcode_status_and_time(self) -> None:
        from assistant.database import insert_fact_login

        cursor = MagicMock()
        cursor.execute.return_value.fetchone.side_effect = [
            (10,),
            (3,),
            (1,),
        ]
        connection = MagicMock()
        connection.cursor.return_value = cursor
        context = MagicMock()
        context.__enter__.return_value = connection
        context.__exit__.return_value = None
        with (
            patch("assistant.database.read_sql_login", return_value={"password": "secret"}),
            patch("assistant.database.read_sql_config", return_value={"fact_table": "FactLogin"}),
            patch("assistant.database.sql_connection", return_value=context),
        ):
            insert_fact_login(5001, "firefox", False, "Acme")
        statements = [str(call.args[0]) for call in cursor.execute.call_args_list]
        update = next(sql for sql in statements if sql.lstrip().upper().startswith("UPDATE"))
        self.assertIn("SendCodeStatus", update)
        self.assertIn("SendCodeTime", update)
        self.assertFalse(any(sql.lstrip().upper().startswith("INSERT") for sql in statements))
        connection.commit.assert_called()

    def test_operator_send_success_requires_site_outcome(self) -> None:
        calls = {"clicked": False}
        outcome = wait_for_operator_send(
            reporter=self.reporter,
            classify=lambda: "sent",
            wait_site=lambda: None,
            wait_captcha=lambda: True,
            input_func=lambda _prompt: "",
        )
        self.assertEqual(outcome, "sent")
        self.assertFalse(calls["clicked"])

    def test_operator_send_unknown_is_not_success(self) -> None:
        outcome = wait_for_operator_send(
            reporter=self.reporter,
            classify=lambda: "unknown",
            wait_site=lambda: None,
            wait_captcha=lambda: True,
            input_func=lambda _prompt: "fail" if "does not show" in _prompt else "",
        )
        self.assertEqual(outcome, "unknown")

    def test_operator_can_skip_instead_of_sending(self) -> None:
        outcome = wait_for_operator_send(
            reporter=self.reporter,
            classify=lambda: "sent",
            wait_site=lambda: None,
            wait_captcha=lambda: True,
            input_func=lambda _prompt: "skip",
        )
        self.assertEqual(outcome, "skipped")


if __name__ == "__main__":
    unittest.main()
