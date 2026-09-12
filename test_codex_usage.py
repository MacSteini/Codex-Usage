"""Offline regression tests; all account responses below are synthetic fixtures."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import codex_usage as usage


def window(used=25, seconds=604800):
    return {
        "used_percent": used,
        "limit_window_seconds": seconds,
        "reset_after_seconds": 3600,
        "reset_at": 1800000000,
    }


def payload():
    # Only the shape of model_usage was live-observed. Values are test data.
    return {
        "plan_type": "test-plan",
        "rate_limit": {"allowed": True, "primary_window": window()},
        "model_usage": {
            "gpt-6-astra": {
                "available": True,
                "available_at": None,
                "credits_would_enable": False,
            }
        },
        "additional_rate_limits": [
            {
                "limit_name": "GPT-5.3-Codex-Spark",
                "rate_limit": {"allowed": True, "primary_window": window(10, 18000)},
            },
            {
                "limit_name": "gpt-reserve",
                "normal_model_slug": "gpt-5.6-luna",
                "rate_limit": {"allowed": True, "primary_window": window(0)},
            },
        ],
    }


def report(data=None, error=None):
    item = {"path": "/wham/usage", "ok": error is None}
    if error is None:
        item.update(status=200, data=payload() if data is None else data)
    else:
        item["error"] = error
    return {
        "retrieved_at_local": "2026-09-12 12:00:00",
        "network_calls_made": 1,
        "endpoints": {"rate_limit_status": item},
    }


def render(func, *args, width=140, **kwargs):
    stream = io.StringIO()
    with (
        redirect_stdout(stream),
        patch.object(usage, "terminal_width", return_value=width),
    ):
        func(*args, **kwargs)
    return stream.getvalue()


class ModelDisplayTests(unittest.TestCase):
    def setUp(self):
        usage.set_colour_mode("never")

    def summary(self, online):
        return render(
            usage.print_quick_summary,
            {
                "retrieved_at_local": online["retrieved_at_local"],
                "online_usage": online,
            },
        )

    def test_available_model_and_quota_displays_agree(self):
        online = report()
        summary = self.summary(online)
        full = render(usage.print_online_usage, online)
        self.assertIn("GPT-6 Astra: Available", summary)
        self.assertIn("Additional limits: 2", summary)
        self.assertIn("Last checked: 2026-09-12 12:00:00", summary)
        self.assertIn("Model availability", full)
        self.assertIn("Available", full)
        self.assertIn("7 days", full)
        self.assertIn("5 hrs", full)
        self.assertIn("75%", full)
        self.assertIn("90%", full)
        self.assertIn("100%", full)
        self.assertIn("gpt-5.6-luna", full)
        self.assertIn("Reserve model", full)
        self.assertNotIn("Reported alternative models", full)
        self.assertNotIn("Weekly window", full)
        self.assertEqual(
            full.count(
                "OpenAI does not report an exact remaining message count for Astra."
            ),
            1,
        )

    def test_unavailable_and_unreported_are_distinct(self):
        cases = [
            (
                {"available": False},
                "Unavailable",
                "currently unavailable for this account",
            ),
            (None, "Status unavailable", "does not confirm whether you have access"),
            ({}, "Status unavailable", "did not provide"),
            ({"available": "false"}, "Status unavailable", "could not be read"),
            ({"available": 1}, "Status unavailable", "could not be read"),
            ([], "Status unavailable", "could not be read"),
        ]
        for entry, status, note in cases:
            with self.subTest(entry=entry):
                data = payload()
                data["model_usage"]["gpt-6-astra"] = entry
                online = report(data)
                self.assertIn(f"GPT-6 Astra: {status}", self.summary(online))
                text = render(usage.print_online_usage, online)
                self.assertIn(note, text)
                self.assertIn("gpt-reserve", text)

    def test_missing_or_malformed_models_do_not_hide_astra(self):
        for models in [None, {}, [], "unexpected", 42]:
            with self.subTest(models=models):
                data = payload()
                data["model_usage"] = models
                text = render(usage.print_online_usage, report(data))
                self.assertIn("GPT-6 Astra", text)
                self.assertIn("Status unavailable", text)
                self.assertNotIn("Traceback", text)
        data.pop("model_usage")
        self.assertIn("GPT-6 Astra: Status unavailable", self.summary(report(data)))

    def test_alternatives_require_explicit_server_signal(self):
        data = payload()
        data["rate_limit_upsell"] = {
            "blocked_model_slug": "gpt-6-astra",
            "fallback_model_slugs": [
                "gpt-5.6-sol",
                "gpt-5.6-sol",
                None,
                {},
                "gpt-6-astra",
            ],
        }
        online = report(data)
        text = render(usage.print_online_usage, online)
        self.assertIn("GPT-6 Astra: Status unclear", self.summary(online))
        self.assertIn("conflicting", text)
        self.assertIn("Reported alternative models: gpt-5.6-sol.", text)
        self.assertIn("No model has been switched", text)
        data["model_usage"]["gpt-6-astra"]["available"] = False
        self.assertIn("GPT-6 Astra: Unavailable", self.summary(report(data)))

    def test_exact_model_quota_block_conflicts_with_available(self):
        data = payload()
        data["additional_rate_limits"].append(
            {"limit_name": "gpt-6-astra", "rate_limit": {"allowed": False}}
        )
        self.assertIn("GPT-6 Astra: Status unclear", self.summary(report(data)))

    def test_optional_unknown_fields_remain_technical(self):
        data = payload()
        data["model_usage"]["gpt-6-astra"].update(
            available_at=1800000000, credits_would_enable=True
        )
        item = report(data)["endpoints"]["rate_limit_status"]
        text = render(usage.print_online_endpoint, "rate_limit_status", item, 30)
        self.assertNotIn("available_at", text)
        self.assertNotIn("credits_would_enable", text)
        technical = render(
            usage.print_technical_endpoint_details, "rate_limit_status", item, 30
        )
        self.assertIn("available_at", technical)
        self.assertIn("credits_would_enable", technical)

    def test_invalid_percentages_are_unknown_not_clamped(self):
        for value in [None, "25", True, -1, 101, float("nan"), float("inf"), [], {}]:
            with self.subTest(value=value):
                data = payload()
                data["additional_rate_limits"] = []
                data["rate_limit"]["primary_window"] = window(value)
                item = report(data)["endpoints"]["rate_limit_status"]
                text = render(
                    usage.print_online_endpoint, "rate_limit_status", item, 30
                )
                self.assertNotIn("%", text)
        for value, remaining in [(0, "100%"), (100, "0%"), (12.5, "87.5%")]:
            data["rate_limit"]["primary_window"] = window(value)
            self.assertIn(remaining, render(usage.print_online_usage, report(data)))

    def test_unknown_durations_and_malformed_additional_quota(self):
        data = payload()
        data["rate_limit"] = {
            "primary_window": window(20, None),
            "secondary_window": window(40, "invalid"),
        }
        data["additional_rate_limits"] += [
            None,
            5,
            {"rate_limit": []},
            {"limit_name": {}, "normal_model_slug": []},
        ]
        text = render(usage.print_online_usage, report(data))
        self.assertIn("Primary window", text)
        self.assertIn("Secondary window", text)
        self.assertIn("GPT-5.3-Codex-Spark", text)
        for additional in [None, "invalid", {}, 42]:
            data["additional_rate_limits"] = additional
            self.assertIn("GPT-6 Astra", render(usage.print_online_usage, report(data)))

    def test_unknown_quota_flags_are_not_python_values(self):
        data = payload()
        data["rate_limit"]["allowed"] = "false"
        text = render(
            usage.print_online_endpoint,
            "rate_limit_status",
            report(data)["endpoints"]["rate_limit_status"],
            30,
        )
        self.assertNotIn("None", text)
        self.assertNotIn("false", text)

    def test_terminal_width_and_control_characters(self):
        data = payload()
        data["model_usage"]["long-" + "模型" * 80 + "\x1b[2J\x1b]0;bad\x07\r"] = {
            "available": False
        }
        item = report(data)["endpoints"]["rate_limit_status"]
        for width in [40, 80, 140]:
            with self.subTest(width=width):
                text = render(
                    usage.print_online_endpoint,
                    "rate_limit_status",
                    item,
                    30,
                    width=width,
                )
                self.assertNotIn("\x1b", text)
                self.assertNotIn("\r", text)
                self.assertNotIn("\x07", text)
                # Prose now wraps in the terminal; structured records still fit.
                table = render(
                    usage.print_usage_table,
                    "Models",
                    ["Model", "Status"],
                    [[name, "Unavailable"] for name in data["model_usage"]],
                    width=width,
                )
                self.assertTrue(
                    all(
                        usage.display_width(line) <= width
                        for line in table.splitlines()
                    )
                )
                self.assertEqual(table.replace("\n", "").count("模型"), 80)
                self.assertNotIn("\x1b", table)
                self.assertIn("模型", text)
                box = render(
                    usage.print_quick_summary,
                    {"online_usage": report(data)},
                    width=width,
                )
                self.assertTrue(
                    all(usage.display_width(line) <= width for line in box.splitlines())
                )


class CollectionAndErrorTests(unittest.TestCase):
    def setUp(self):
        usage.set_colour_mode("never")

    def test_no_extra_get_per_model_and_json_preserves_fields(self):
        data = payload()
        data["email"] = "synthetic@example.invalid"
        data["account_id"] = "synthetic-account"
        data["access_token"] = "synthetic-secret"
        with (
            patch.object(usage, "load_auth", return_value=("test", "test")),
            patch.object(
                usage,
                "fetch_json",
                return_value={"ok": True, "status": 200, "data": data},
            ) as fetch,
        ):
            collected = usage.export_json("online-usage", 30, 30)
            self.assertEqual(fetch.call_count, len(usage.ONLINE_ENDPOINTS))
            self.assertEqual(
                [c.args[0] for c in fetch.call_args_list],
                list(usage.ONLINE_ENDPOINTS.values()),
            )
        raw = collected["endpoints"]["rate_limit_status"]["data"]
        self.assertEqual(raw["model_usage"], data["model_usage"])
        self.assertEqual(raw["additional_rate_limits"], data["additional_rate_limits"])
        text = json.dumps(collected)
        for secret in [
            "synthetic@example.invalid",
            "synthetic-account",
            "synthetic-secret",
        ]:
            self.assertNotIn(secret, text)
        self.assertEqual(data["account_id"], "synthetic-account")

    def test_csv_prioritises_model_fields_and_keeps_shape(self):
        data = payload()
        data["rate_limit_upsell"] = {
            "blocked_model_slug": "gpt-6-astra",
            "fallback_model_slugs": ["gpt-5.6-sol"],
        }
        online = report(data)
        fields = [
            r
            for r in usage.rows_for_csv("online-usage", online, 40)
            if r["section"] == "online_field"
        ]
        paths = [r["field"] for r in fields]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(paths[0], "model_usage.gpt-6-astra.available")
        self.assertIn("rate_limit_upsell.fallback_model_slugs[0]", paths)
        self.assertIn("additional_rate_limits[1].normal_model_slug", paths)
        self.assertEqual(set(fields[0]), {"section", "name", "field", "value"})
        for top in [1, 3, 8]:
            rows = usage.rows_for_csv("online-usage", online, top)
            self.assertLessEqual(sum(r["section"] == "online_field" for r in rows), top)

    def test_refresh_failure_replaces_success_and_other_endpoint_survives(self):
        responses = [{"ok": True, "status": 200, "data": payload()}] + [
            {"ok": True, "status": 200, "data": {}} for _ in range(3)
        ]
        responses += [{"ok": False, "status": 429}] + [
            {"ok": True, "status": 200, "data": {"stats": {"lifetime_tokens": 12345}}}
            for _ in range(3)
        ]
        with (
            patch.object(usage, "load_auth", return_value=("test", "test")),
            patch.object(usage, "fetch_json", side_effect=responses),
        ):
            first = usage.collect_online_usage()
            second = usage.collect_online_usage()
        text = render(usage.print_online_usage, second)
        self.assertIn("temporarily limited", text)
        self.assertIn("12,345", text)
        self.assertTrue(first["endpoints"]["rate_limit_status"]["ok"])
        self.assertIn(
            "GPT-6 Astra: Status unavailable",
            "\n".join(usage.quick_summary_lines({"online_usage": second})),
        )

    def test_endpoint_failures_are_friendly(self):
        cases = [
            ({"status": 401}, "sign-in could not be verified"),
            ({"status": 403}, "does not establish whether you have Astra access"),
            ({"status": 429}, "does not mean your Astra allowance is exhausted"),
            ({"status": 404}, "currently unavailable"),
            ({"status": 503}, "currently unavailable"),
            ({"error": "Timed out whilst fetching data."}, "currently unavailable"),
            (
                {"status": 200, "error": "Response was not valid JSON"},
                "currently unavailable",
            ),
        ]
        for error, phrase in cases:
            with self.subTest(error=error):
                online = report(error=error)
                text = render(usage.print_online_usage, online)
                self.assertIn(phrase, " ".join(text.split()))
                self.assertIn("GPT-6 Astra", text)
                self.assertIn("Status unavailable", text)
        malformed = report()
        malformed["endpoints"]["rate_limit_status"]["data"] = []
        self.assertIn("Status unavailable", render(usage.print_online_usage, malformed))

    def test_auth_files_fail_without_printing_credentials_or_aborting_menu_collectors(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            for content in [
                None,
                "broken",
                "null",
                "[]",
                "42",
                "{}",
                '{"tokens": []}',
                '{"tokens":{"access_token": 1,"account_id": "private"}}',
            ]:
                with (
                    self.subTest(content=content),
                    patch.object(usage, "AUTH_PATH", path),
                    patch.object(usage, "fetch_json") as fetch,
                ):
                    if content is None:
                        path.unlink(missing_ok=True)
                    else:
                        path.write_text(content)
                    with self.assertRaises(usage.CodexAuthError):
                        usage.load_auth()
                    summary = usage.collect_quick_summary()
                    self.assertEqual(summary["online_usage"]["network_calls_made"], 0)
                    self.assertFalse(summary["reset_credits"]["ok"])
                    text = render(usage.print_online_usage, summary["online_usage"])
                    self.assertIn("Sign in to Codex", text)
                    self.assertNotIn("private", text)
                    fetch.assert_not_called()

    def test_txt_export_uses_model_report_and_never_calls_a_model(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(usage, "EXPORT_DIR", Path(directory)),
            patch.object(usage, "load_auth", return_value=("test", "test")),
            patch.object(
                usage,
                "fetch_json",
                return_value={"ok": True, "status": 200, "data": payload()},
            ) as fetch,
        ):
            path = usage.export_report("online-usage", "txt", 30, 30, 7)
            text = path.read_text()
            self.assertIn("Model availability", text)
            self.assertIn("Remaining", text)
            self.assertNotIn("\x1b", text)
            self.assertEqual(fetch.call_count, len(usage.ONLINE_ENDPOINTS))

    def test_real_local_and_all_reports_remain_reachable_in_menu(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(usage, "AUTH_PATH", Path(directory) / "auth.json"),
            patch.object(usage, "CODEX_HOME", Path(directory)),
            patch.object(usage, "fetch_json") as fetch,
            patch.object(usage, "menu_clear"),
            patch(
                "builtins.input",
                side_effect=["4", "r", "m", "8", "3", "m", "1", "m", "q"],
            ),
            patch.object(sys.stdin, "isatty", return_value=True),
        ):
            text = render(usage.main, ["menu", "--no-colour"])
            self.assertIn("Local", text)
            self.assertIn("Bye.", text)
            self.assertNotIn("Traceback", text)
            fetch.assert_not_called()

    def test_standalone_missing_auth_keeps_exit_one(self):
        with tempfile.TemporaryDirectory() as directory:
            env = dict(os.environ, CODEX_HOME=directory)
            for command in ["online-usage", "resets", "all"]:
                result = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(Path(usage.__file__)),
                        command,
                        "--no-colour",
                    ],
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("Sign in to Codex", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_menu_no_colour_survives_report_and_refresh_on_tty(self):
        class TerminalOutput(io.StringIO):
            def isatty(self):
                return True

        output = TerminalOutput()
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(usage, "AUTH_PATH", Path(directory) / "auth.json"),
            patch.object(usage, "CODEX_HOME", Path(directory)),
            patch.object(usage, "menu_clear"),
            patch("builtins.input", side_effect=["4", "1", "r", "m", "1", "m", "q"]),
            patch.object(sys.stdin, "isatty", return_value=True),
            redirect_stdout(output),
        ):
            usage.main(["menu", "--no-colour"])
        self.assertIn("Model availability", output.getvalue())
        self.assertNotIn("\x1b", output.getvalue())

    def test_menu_can_refresh_open_online_and_reach_local_without_auth(self):
        # Input and network/auth boundaries are replaced; the real menu and online renderer run.
        choices = ["4", "1", "r", "b", "m", "8", "3", "m", "q"]
        output = io.StringIO()
        with (
            patch.object(
                usage, "load_auth", side_effect=usage.CodexAuthError(usage.AUTH_HELP)
            ),
            patch.object(usage, "fetch_json") as fetch,
            patch.object(usage, "menu_clear"),
            patch("builtins.input", side_effect=choices),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(
                usage,
                "cmd_local_usage",
                side_effect=lambda args: print("Local report reached"),
            ) as local,
            redirect_stdout(output),
        ):
            usage.main(["menu", "--no-colour"])
        text = output.getvalue()
        self.assertIn("4) Show online usage, models and profile", text)
        self.assertIn("Local report reached", text)
        self.assertIn("Sign in to Codex", text)
        self.assertGreaterEqual(text.count("GPT-6 Astra"), 3)
        self.assertNotIn("CodexAuthError", text)
        self.assertIn("Bye.", text)
        local.assert_called_once()
        fetch.assert_not_called()


class OnlineMenuTests(unittest.TestCase):
    def setUp(self):
        usage.set_colour_mode("never")

    def run_menu(self, choices, snapshots=None, width=100):
        output = io.StringIO()
        with (
            redirect_stdout(output),
            patch.object(usage, "terminal_width", return_value=width),
            patch.object(usage, "menu_clear", side_effect=lambda: print("\f")),
            patch("builtins.input", side_effect=choices),
            patch.object(
                usage, "collect_online_usage", side_effect=snapshots or [report()]
            ) as collect,
        ):
            result = usage.menu_online_usage(5)
        return result, output.getvalue().split("\f"), collect

    def test_entry_shows_only_menu_and_does_not_collect(self):
        result, screens, collect = self.run_menu(["m"])
        self.assertEqual(result, "menu")
        text = "".join(screens)
        self.assertIn("3) Additional limits", text)
        self.assertIn("extra quotas, not remaining messages", text)
        self.assertIn("Select a view to load online data.", text)
        for detail in [
            "test-plan",
            "Rate-limit windows",
            "Filtered raw fields",
            "/wham/usage",
        ]:
            self.assertNotIn(detail, text)
        collect.assert_not_called()

    def test_view_switches_share_snapshot_and_back_navigation(self):
        result, screens, collect = self.run_menu(["1", "b", "2", "b", "3", "b", "m"])
        self.assertEqual(result, "menu")
        collect.assert_called_once_with(allow_missing_auth=True)
        self.assertIn("GPT-6 Astra", screens[2])
        self.assertNotIn("Rate-limit windows", screens[2])
        self.assertIn("Main Codex limits", screens[4])
        self.assertIn("test-plan", screens[4])
        self.assertNotIn("gpt-reserve", screens[4])
        self.assertIn("gpt-reserve", screens[6])
        self.assertNotIn("test-plan", screens[6])
        for index in [2, 4, 6]:
            self.assertIn("2026-09-12 12:00:00", screens[index])
            self.assertNotIn("Filtered raw fields", screens[index])

    def test_refresh_replaces_success_on_failure_and_can_recover(self):
        failed = report(error={"status": 429})
        failed["retrieved_at_local"] = "2026-09-12 12:01:00"
        recovered = report()
        recovered["retrieved_at_local"] = "2026-09-12 12:02:00"
        _, screens, collect = self.run_menu(
            ["1", "r", "b", "3", "r", "m"], [report(), failed, recovered]
        )
        self.assertEqual(collect.call_count, 3)
        self.assertIn("Available", screens[2])
        self.assertIn("Status unavailable", screens[3])
        self.assertIn("2026-09-12 12:01:00", screens[3])
        self.assertNotIn("Available", screens[3])
        self.assertNotIn("gpt-reserve", screens[5])
        self.assertIn("temporarily limited", screens[5])
        self.assertIn("gpt-reserve", screens[6])
        self.assertIn("2026-09-12 12:02:00", screens[6])

    def test_refresh_from_menu_does_not_open_a_report(self):
        _, screens, collect = self.run_menu(["r", "m"])
        collect.assert_called_once()
        self.assertIn("Queried at", screens[2])
        self.assertNotIn("test-plan", screens[2])

    def test_technical_details_select_one_endpoint_and_return(self):
        data = report()
        data["endpoints"]["profile"] = {
            "ok": True,
            "path": "/synthetic-profile",
            "data": {"stats": {"lifetime_tokens": 123}},
        }
        _, screens, collect = self.run_menu(["7", "1", "b", "b", "m"], [data])
        collect.assert_called_once()
        self.assertIn("select an endpoint", screens[2])
        self.assertNotIn("Filtered raw fields", screens[2])
        self.assertIn("Filtered raw fields", screens[3])
        self.assertIn("/wham/usage", screens[3])
        self.assertNotIn("/synthetic-profile", screens[3])
        self.assertIn("select an endpoint", screens[4])
        self.assertIn("1) Model availability", screens[5])

    def test_quit_eof_and_invalid_choices_do_not_fetch(self):
        for choices in [["q"], ["invalid", "m"], [EOFError()]]:
            with self.subTest(choices=choices):
                result, _, collect = self.run_menu(choices)
                self.assertIn(result, {"menu", "quit"})
                collect.assert_not_called()

    def test_each_view_uses_only_its_data_and_keeps_partial_success(self):
        data = report(error={"status": 503})
        data["endpoints"].update(
            {
                "profile": {"ok": True, "data": {"stats": {"lifetime_tokens": 12345}}},
                "daily_token_usage_breakdown": {
                    "ok": True,
                    "data": {
                        "data": [
                            {
                                "date": "2099-01-01",
                                "models": [
                                    {"model": "synthetic-daily-model", "credits": 7}
                                ],
                            }
                        ]
                    },
                },
                "credit_usage_events": {
                    "ok": True,
                    "data": {
                        "data": [{"type": "synthetic-credit-event", "credits": 9}]
                    },
                },
            }
        )
        for view, present, absent in [
            ("4", "synthetic-daily-model", "synthetic-credit-event"),
            ("5", "synthetic-credit-event", "2099-01-01"),
            ("6", "12,345", "synthetic-credit-event"),
        ]:
            with self.subTest(view=view):
                text = render(usage.print_online_view, data, view, 5)
                self.assertIn(present, text)
                self.assertNotIn(absent, text)
                self.assertNotIn("Filtered raw fields", text)
        for view in ["1", "2", "3"]:
            self.assertIn("unavailable", render(usage.print_online_view, data, view, 5))

    def test_credits_are_separate_from_main_quota(self):
        obj = payload()
        obj["credits"] = {"balance": 123, "has_credits": True}
        data = report(obj)
        credits = render(usage.print_online_view, data, "5", 5)
        self.assertIn("Credit balance", credits)
        self.assertIn("123", credits)
        self.assertNotIn("Rate-limit windows", credits)
        self.assertNotIn(
            "Credit balance", render(usage.print_online_view, data, "2", 5)
        )

    def test_daily_total_from_overview_remains_accessible(self):
        data = report()
        data["endpoints"]["daily_token_usage_breakdown"] = {
            "ok": True,
            "data": {"data": [{"date": "2099-01-01", "total": 4321}]},
        }
        text = render(usage.print_online_view, data, "4", 5)
        self.assertIn("4321", text)
        self.assertIn("2099-01-01", text)

    def test_profile_field_names_stay_out_of_interactive_statistics(self):
        data = report()
        data["endpoints"]["profile"] = {
            "ok": True,
            "data": {"profile": {"synthetic_field": None}, "stats": {}},
        }
        self.assertNotIn(
            "synthetic_field", render(usage.print_online_view, data, "6", 5)
        )
        self.assertIn("synthetic_field", render(usage.print_online_usage, data))

    def test_real_collector_only_fetches_on_selection_and_refresh(self):
        with (
            patch.object(usage, "load_auth", return_value=("synthetic", "synthetic")),
            patch.object(
                usage, "fetch_json", return_value={"ok": True, "data": payload()}
            ) as fetch,
            patch.object(usage, "menu_clear"),
            patch(
                "builtins.input", side_effect=["1", "b", "3", "b", "7", "1", "r", "m"]
            ),
        ):
            render(usage.menu_online_usage, 5)
        self.assertEqual(fetch.call_count, 2 * len(usage.ONLINE_ENDPOINTS))
        self.assertEqual(
            [call.args[0] for call in fetch.call_args_list],
            list(usage.ONLINE_ENDPOINTS.values()) * 2,
        )

    def test_main_menu_online_aliases_open_submenu(self):
        for alias in ["4", "o", "online", "online-usage"]:
            with (
                self.subTest(alias=alias),
                patch.object(
                    usage,
                    "collect_quick_summary",
                    return_value={"online_usage": report()},
                ),
                patch.object(usage, "menu_clear"),
                patch.object(
                    usage, "menu_online_usage", return_value="menu"
                ) as submenu,
                patch.object(usage, "cmd_online_usage") as full,
                patch("builtins.input", side_effect=[alias, "q"]),
            ):
                text = render(usage.main, ["menu", "--no-colour"])
                submenu.assert_called_once_with(10)
                full.assert_not_called()
                for option in range(1, 9):
                    self.assertIn(f"{option})", text)


class ProseAndCliTests(unittest.TestCase):
    def setUp(self):
        usage.set_colour_mode("never")

    def test_prose_uses_native_wrap_and_preserves_paragraphs_and_lists(self):
        paragraph = "A long explanatory paragraph with normal prose. " * 5
        source = (
            paragraph
            + "\n\n• First item\n• Second item\nLast\x1b[2J\x1b]0;bad\x07\rline"
        )
        for width in [40, 80, 160]:
            with self.subTest(width=width):
                text = render(usage.explain, source, width=width)
                self.assertEqual(
                    text,
                    paragraph.strip()
                    + "\n\n• First item\n• Second item\nLast line\n\n",
                )
                self.assertNotIn("\x1b", text)

    def test_online_intro_and_settings_are_not_hard_wrapped(self):
        for width in [40, 80, 160]:
            text = render(usage.print_online_usage, report(), width=width)
            self.assertIn(
                "rate-limit windows, credits, and profile statistics. It uses", text
            )
            self.assertNotIn("kept at the bottom", text)
            with patch.object(usage, "menu_clear"):
                settings = render(usage.menu_show_settings_help, 10, 30, 7, width=width)
            self.assertIn("during this run. They do not change", settings)
            self.assertNotIn("\x1b", text + settings)

    def test_cli_and_exports_never_enter_interactive_navigation(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(usage, "collect_online_usage", return_value=report()),
            patch.object(
                usage,
                "menu_online_usage",
                side_effect=AssertionError("Unexpected menu"),
            ),
            patch("builtins.input", side_effect=AssertionError("Unexpected prompt")),
        ):
            text = render(usage.main, ["online-usage", "--no-colour"])
            self.assertIn("Rate-limit windows", text)
            self.assertIn("Filtered raw fields", text)
            self.assertNotIn("Choose an option", text)
            raw = json.loads(render(usage.main, ["online-usage", "--json"]))
            self.assertEqual(raw, report())
            for fmt in ["txt", "json", "csv"]:
                destination = Path(directory) / f"synthetic.{fmt}"
                with patch.object(usage, "export_path", return_value=destination):
                    path = usage.export_report("online-usage", fmt, 30, 30, 7)
                exported = path.read_text()
                self.assertNotIn("Choose an option", exported)
                self.assertNotIn("[b] Back", exported)
                if fmt == "json":
                    self.assertEqual(json.loads(exported), report())
                elif fmt == "txt":
                    self.assertIn("Filtered raw fields", exported)
                    self.assertNotIn("\x1b", exported)
                else:
                    self.assertIn("online_field", exported)


if __name__ == "__main__":
    unittest.main()
