from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import ExitStack
from itertools import cycle
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor_clash_verge as monitor


class LogFileTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log_dir = self.root / "logs"
        patcher = mock.patch.object(monitor, "DEFAULT_LOG_DIR", self.log_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(monitor.close_log_file)

    def args(self, log_file=None, no_log_file=False):
        return SimpleNamespace(log_file=log_file, no_log_file=no_log_file)

    def test_default_appends_sessions_and_preserves_console_format(self):
        path = monitor.setup_log_file(self.args())
        with mock.patch.object(monitor.sys, "stdout", new_callable=io.StringIO) as console:
            monitor.log("\033[32m中文\033[0m", "ok", sep="|", end="")
            monitor.log("!")
            self.assertEqual(console.getvalue(), "\033[32m中文\033[0m|ok!\n")
        with mock.patch.object(monitor.sys, "stderr", new_callable=io.StringIO):
            monitor.log("error", file=monitor.sys.stderr)
        monitor.close_log_file()
        monitor.setup_log_file(self.args())
        monitor.close_log_file()
        self.assertEqual(path, self.log_dir / "clash-monitor.log")
        content = path.read_text(encoding="utf-8")
        self.assertIn("中文|ok!\nerror\n", content)
        self.assertNotIn("\033", content)
        self.assertEqual(content.count("会话开始："), 2)
        self.assertEqual(content.count("会话结束："), 2)
        self.assertFalse(list(self.root.glob("*.log")))

    def test_relative_filename_goes_under_logs_and_absolute_override_is_respected(self):
        path = monitor.setup_log_file(self.args("checks/validation.log"))
        self.assertEqual(path, self.log_dir / "checks/validation.log")
        self.assertTrue(path.is_file())
        custom = self.root / "external" / "custom.log"
        self.assertEqual(monitor.setup_log_file(self.args(str(custom))), custom)
        self.assertTrue(custom.is_file())

    def test_rotation_bounds_backups_and_keeps_files_private(self):
        self.log_dir.mkdir()
        archive = self.log_dir / "archive"
        archive.mkdir()
        historical = archive / "old.log"
        historical.write_text("historical", encoding="utf-8")
        path = self.log_dir / "clash-monitor.log"
        path.write_text("previous run\n", encoding="utf-8")
        path.chmod(0o644)
        with mock.patch.object(monitor, "MAX_LOG_BYTES", 256), mock.patch.object(
            monitor, "LOG_BACKUP_COUNT", 2,
        ), mock.patch.object(monitor.sys, "stdout", new_callable=io.StringIO):
            monitor.setup_log_file(self.args())
            for index in range(10):
                monitor.log(f"record-{index}: " + "x" * 160)
            monitor.close_log_file()
        files = sorted(self.log_dir.glob("clash-monitor.log*"))
        self.assertEqual([p.name for p in files], [
            "clash-monitor.log", "clash-monitor.log.1", "clash-monitor.log.2",
        ])
        content = "".join(p.read_text(encoding="utf-8") for p in files)
        self.assertIn("record-9:", content)
        self.assertNotIn("record-0:", content)
        for log_path in files:
            self.assertEqual(stat.S_IMODE(log_path.stat().st_mode), 0o600)
        self.assertEqual(historical.read_text(encoding="utf-8"), "historical")

    def test_disabled_logging_does_not_create_files_and_closes_previous_session(self):
        self.assertIsNone(monitor.setup_log_file(self.args("ignored.log", True)))
        self.assertFalse(self.log_dir.exists())
        path = monitor.setup_log_file(self.args())
        monitor.setup_log_file(self.args(no_log_file=True))
        self.assertIsNone(monitor.LOG_FILE)
        before = path.read_bytes()
        with mock.patch.object(monitor.sys, "stdout", new_callable=io.StringIO):
            monitor.log("console only")
        self.assertEqual(path.read_bytes(), before)


class CompactRoundTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        with mock.patch.object(sys, "argv", ["monitor"]):
            self.args = monitor.parse_args()
        self.controller = monitor.Controller()
        self.system_proxy = stack.enter_context(mock.patch.object(monitor, "system_proxy_status", return_value=(True, "系统代理：接入配置正常")))
        self.connections = [
            {"metadata": {"host": host, "sourceIP": "127.0.0.1", "sourcePort": port}, "chains": ["node", group]}
            for host, port, group in (
                ("daily-cloudcode-pa.googleapis.com", 50001, "Google"),
                ("www.youtube.com", 50002, "Google"),
                ("www.cloudflare.com", 50003, "Cloudflare"),
            )
        ]
        responses = {
            "/configs": {"mode": "rule", "mixed-port": 7897},
            "/proxies": {"proxies": {}},
            "/connections": {"connections": self.connections},
        }
        stack.enter_context(mock.patch.object(monitor, "api_json", side_effect=lambda _c, path, **_kw: responses[path]))
        stack.enter_context(mock.patch.object(monitor, "detect_active_runtime_config", return_value=""))
        stack.enter_context(mock.patch.object(monitor, "base_proxy_names_for_args", return_value=set()))
        stack.enter_context(mock.patch.object(monitor, "fetch_rules", return_value=[]))
        stack.enter_context(mock.patch.object(monitor, "route_source_type", return_value="owned"))
        self.chain = stack.enter_context(mock.patch.object(monitor, "current_route_chain", return_value=["rule", "OpenAI", "node"]))
        self.real_probe = monitor.guarded_comprehensive_route_check
        self.probe = stack.enter_context(mock.patch.object(monitor, "guarded_comprehensive_route_check", return_value=(True, "protocol details")))
        self.switch = stack.enter_context(mock.patch.object(monitor, "auto_switch_if_needed", side_effect=AssertionError("unexpected switch")))
        stack.enter_context(mock.patch.object(monitor, "run_delay_checks", side_effect=AssertionError("unexpected node test")))
        self.connect = stack.enter_context(mock.patch("http.client.HTTPSConnection"))
        self.google_region_connection = mock.Mock()
        self.trace_connection = mock.Mock()
        self.connect.side_effect = cycle((
            self.connect.return_value,
            self.google_region_connection,
            self.trace_connection,
        ))
        self.connect.return_value.sock.getsockname.return_value = ("127.0.0.1", 50001)
        self.google_region_connection.sock.getsockname.return_value = ("127.0.0.1", 50002)
        self.trace_connection.sock.getsockname.return_value = ("127.0.0.1", 50003)
        self.antigravity_response = self.connect.return_value.getresponse.return_value
        self.antigravity_reply(401, "application/json", b'{"error":{"code":401,"status":"UNAUTHENTICATED"}}')
        self.reply(self.google_region_connection, 200, "text/html; charset=utf-8", b'{"INNERTUBE_CONTEXT_GL":"SG"}')
        self.reply(self.trace_connection, 200, "text/plain; charset=UTF-8", b"loc=SG\n")

    def antigravity_reply(self, status, content_type, body):
        self.reply(self.connect.return_value, status, content_type, body)

    def google_region_reply(self, status, content_type, body, location=""):
        self.reply(self.google_region_connection, status, content_type, body, location=location)

    def reply(self, connection, status, content_type, body, location=""):
        response = connection.getresponse.return_value
        response.status = status
        headers = {"Content-Type": content_type, "Location": location}
        response.getheader.side_effect = lambda name, default="": headers.get(name, default)

        def getresponse():
            response.read1.side_effect = io.BytesIO(body).read
            return response

        connection.getresponse.side_effect = getresponse

    def run_round(self, previous=None, *, active_node_since=None, last_antigravity_node=""):
        with mock.patch.object(sys, "stdout", new_callable=io.StringIO) as console:
            outcome = monitor.run_once(
                self.controller, {}, self.args, [],
                previous_log_state=previous,
                active_node_since=active_node_since,
                last_antigravity_node=last_antigravity_node,
            )
        return outcome, console.getvalue()

    def test_system_proxy_warning_is_visible_without_switching_nodes(self):
        healthy, _ = self.run_round()
        self.system_proxy.return_value = (False, "系统代理：警告：未完整接入当前 Clash")
        warning, details = self.run_round(healthy.log_state)
        self.assertIn("系统代理：警告", details)
        self.assertTrue(warning.route_ok)
        self.assertTrue(warning.had_errors)
        self.assertEqual(0, warning.route_failure_streak)
        repeated, details = self.run_round(warning.log_state)
        self.assertGreater(len(details.strip().splitlines()), 1)
        self.assertIn("系统代理：警告", details)
        self.assertIn("protocol details", details)
        self.assertIn("rule => OpenAI => node", details)
        self.assertTrue(repeated.had_errors)
        self.switch.assert_not_called()

    def test_healthy_rounds_write_one_line_to_console_and_file(self):
        temp = self.stack.enter_context(tempfile.TemporaryDirectory())
        self.stack.enter_context(mock.patch.object(monitor, "DEFAULT_LOG_DIR", Path(temp)))
        path = monitor.setup_log_file(self.args)
        self.stack.callback(monitor.close_log_file)
        before = path.read_text(encoding="utf-8")
        first, output1 = self.run_round()
        _, output2 = self.run_round(first.log_state)
        self.assertFalse(first.had_errors)
        for output in (output1, output2):
            self.assertEqual(len(output.splitlines()), 1)
            self.assertRegex(
                output,
                r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| Codex 免登录连通性验证：通过"
                r" \| Antigravity API：可达（匿名 HTTP 401，入口正常）"
                r" \| 出口地区：Google SG / Cloudflare SG（与 Antigravity 同节点 node）\n$",
            )
            self.assertNotIn("当前路径", output)
            self.assertNotIn("系统代理", output)
            self.assertNotIn("protocol details", output)
        self.assertEqual(path.read_text(encoding="utf-8"), before + output1 + output2)
        self.switch.assert_not_called()

    def test_antigravity_uses_the_mixed_port_and_no_credentials(self):
        with mock.patch.dict(os.environ, {"NO_PROXY": "*"}):
            self.run_round()
        self.assertEqual(3, self.connect.call_count)
        self.assertEqual(("127.0.0.1", 7897), self.connect.call_args.args)
        connection = self.connect.return_value
        connection.set_tunnel.assert_called_once_with("daily-cloudcode-pa.googleapis.com", 443)
        request = connection.request.call_args
        self.assertEqual(("POST", "/v1internal:fetchAvailableModels"), request.args)
        self.assertEqual(b"{}", request.kwargs["body"])
        self.assertNotIn("Authorization", request.kwargs["headers"])
        self.antigravity_response.close.assert_called_once()
        connection.close.assert_called_once()
        self.google_region_connection.set_tunnel.assert_called_once_with("www.youtube.com", 443)
        google_request = self.google_region_connection.request.call_args
        self.assertEqual(("GET", "/premium"), google_request.args)
        self.assertNotIn("Authorization", google_request.kwargs["headers"])
        self.trace_connection.set_tunnel.assert_called_once_with("www.cloudflare.com", 443)
        trace_request = self.trace_connection.request.call_args
        self.assertEqual(("GET", "/cdn-cgi/trace"), trace_request.args)
        self.assertNotIn("Authorization", trace_request.kwargs["headers"])

    def test_exit_region_shows_when_the_proxy_nodes_differ_and_avoids_false_switch(self):
        self.connections[1]["chains"] = ["yt-hk-node", "YouTube"]
        self.google_region_reply(200, "text/html", b'{"INNERTUBE_CONTEXT_GL":"HK"}')
        self.connections[2]["chains"] = ["other-node", "Cloudflare"]
        outcome, output = self.run_round()
        self.assertIn("Google 检测节点 yt-hk-node 与 Antigravity 节点 node 不同，不用于判定", output)
        self.assertIn("Cloudflare 检测节点 other-node，Antigravity 节点 node", output)
        self.assertTrue(outcome.route_ok)
        self.assertFalse(outcome.had_errors)
        self.switch.assert_not_called()

    def test_exit_region_marks_missing_live_route_evidence(self):
        self.connections.clear()
        outcome, output = self.run_round()
        self.assertIn("出口地区：Google SG / Cloudflare SG（未核对 Antigravity 节点）", output)
        self.assertFalse(outcome.had_errors)

    def test_exit_region_requires_a_country_in_a_valid_trace_response(self):
        for status, content_type, body in (
            (200, "text/plain", b"colo=SIN\nloc=XX\n"),
            (200, "text/html", b"<html>\nloc=SG\n</html>"),
            (302, "text/plain", b"loc=SG\n"),
        ):
            with self.subTest(status=status, content_type=content_type):
                self.reply(self.trace_connection, status, content_type, body)
                outcome, output = self.run_round()
                self.assertIn("Cloudflare 未测得", output)
                self.assertFalse(outcome.had_errors)

    def test_google_region_supports_consent_redirect_gl_parameter(self):
        self.google_region_reply(302, "text/html", b"", location="https://consent.youtube.com/m?continue=1&gl=DE&hl=en")
        self.reply(self.trace_connection, 200, "text/plain", b"loc=DE\n")
        outcome, output = self.run_round()
        self.assertIn("Google DE / Cloudflare DE", output)
        self.assertTrue(outcome.route_ok)
        self.assertFalse(outcome.had_errors)

    def test_google_ip_drift_to_cn_triggers_switch_even_when_cloudflare_reports_us(self):
        self.args.failure_threshold = 1
        self.args.current_only = True
        self.google_region_reply(200, "text/html", b'{"INNERTUBE_CONTEXT_GL":"CN"}')
        self.reply(self.trace_connection, 200, "text/plain", b"loc=US\n")
        self.switch.side_effect = lambda *_a, **_kw: monitor.SwitchOutcome(
            route_ok=True, switched=True, source_type="owned",
        )
        outcome, output = self.run_round()
        self.assertIn("Google CN / Cloudflare US", output)
        self.assertIn("疑似 Google IP 送中或双栈分流差异", output)
        self.assertIn("Google 判定出口地区 CN 不支持 Antigravity", output)
        self.assertTrue(outcome.route_ok)
        self.assertTrue(outcome.had_errors)
        self.assertEqual(0, outcome.route_failure_streak)
        self.switch.assert_called_once()

    def test_antigravity_reports_a_region_denial_without_switching_when_disabled(self):
        body = (b'{"error":{"code":400,"status":"FAILED_PRECONDITION",'
                b'"message":"User location is not supported for the API use."}}')
        self.args.failure_threshold = 1
        self.args.antigravity_switch = False
        for content_type, payload in (
            ("application/json; charset=UTF-8", body),
            ("text/event-stream", body),
            ("text/event-stream", b"event: error\r\ndata: " + body + b"\r\n\r\n"),
        ):
            with self.subTest(content_type=content_type, payload=payload):
                self.antigravity_reply(400, content_type, payload)
                outcome, output = self.run_round()
                self.assertIn("Antigravity API：受阻（HTTP 400 / FAILED_PRECONDITION，地区不支持）", output)
                self.assertTrue(outcome.route_ok)
                self.assertTrue(outcome.had_errors)
                self.assertEqual(0, outcome.route_failure_streak)
        self.switch.assert_not_called()

    def test_antigravity_reports_google_detected_location_and_can_trigger_switch(self):
        self.args.failure_threshold = 1
        self.args.current_only = True
        for metadata, expected in (({"detected_location": "CN"}, "detected_location=CN"),
                                   ({}, "检测地区未知")):
            with self.subTest(metadata=metadata):
                self.switch.reset_mock()
                self.switch.side_effect = lambda *_a, **_kw: monitor.SwitchOutcome(
                    route_ok=True, switched=True, source_type="owned",
                )
                body = json.dumps({"error": {"code": 403, "status": "PERMISSION_DENIED", "details": [{
                    "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                    "reason": "LOCATION_NOT_ELIGIBLE",
                    "metadata": metadata,
                }]}}).encode()
                self.antigravity_reply(403, "application/json", body)
                outcome, output = self.run_round()
                self.assertIn("HTTP 403 / LOCATION_NOT_ELIGIBLE，地区不支持", output)
                self.assertIn(expected, output)
                self.assertTrue(outcome.had_errors)
                self.switch.assert_called_once()

    def test_antigravity_client_log_reports_past_region_separately_from_current_probe(self):
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        path = Path(folder) / "language_server.log"
        body = json.dumps({"error": {"code": 403, "status": "PERMISSION_DENIED", "details": [{
            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
            "reason": "LOCATION_NOT_ELIGIBLE",
            "metadata": {"detected_location": "CN"},
        }]}}, indent=2)
        path.write_text(
            "ERROR: STDERR E1130 12:14:26.807000 123 aicode.go:519] HTTP 403\n"
            + body + "\nINFO: STDERR I1130 12:19:26.807000 123 aicode.go:519] later request\n",
            encoding="utf-8",
        )
        with mock.patch.object(sys, "argv", ["monitor", "--antigravity-client-log", str(path)]):
            self.args = monitor.parse_args()
        outcome, output = self.run_round()
        self.assertIn("Antigravity API：可达（匿名 HTTP 401，入口正常）", output)
        self.assertIn("Antigravity 客户端最近一次地区拒绝（历史", output)
        self.assertIn("11-30 12:14:26", output)
        self.assertIn("detected_location=CN", output)
        self.assertTrue(outcome.route_ok)
        self.assertFalse(outcome.had_errors)
        self.switch.assert_not_called()

    def test_antigravity_client_log_circuit_breaker_trips_only_for_post_switch_denials(self):
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        path = Path(folder) / "language_server.log"
        now = monitor.time.localtime()
        stamp = monitor.time.strftime("%m%d %H:%M:%S", now)
        path.write_text(
            f"ERROR: STDERR E{stamp}.100000 123 errorreport.go:282] "
            "User location is not supported for the API use {'API status': 'FAILED_PRECONDITION', 'HTTP code': '400'}\n",
            encoding="utf-8",
        )
        with mock.patch.object(sys, "argv", [
            "monitor", "--current-only", "--failure-threshold", "1", "--antigravity-client-log", str(path),
        ]):
            self.args = monitor.parse_args()
        self.switch.side_effect = lambda *_a, **_kw: monitor.SwitchOutcome(
            route_ok=True, switched=True, source_type="owned",
        )
        past_start = monitor.time.time() - 60.0
        tripped, output = self.run_round(active_node_since=past_start, last_antigravity_node="node")
        self.assertIn("Antigravity 客户端实时地区拒绝", output)
        self.assertIn("已触发当前节点熔断", output)
        self.assertTrue(tripped.had_errors)
        self.switch.assert_called_once()
        self.assertGreaterEqual(tripped.active_node_since, past_start + 59.0)

        # Next round after switch must treat that same old log line as historical.
        self.switch.reset_mock()
        self.switch.side_effect = AssertionError("unexpected switch")
        settled, output2 = self.run_round(
            tripped.log_state,
            active_node_since=tripped.active_node_since + 1.0,
            last_antigravity_node=tripped.last_antigravity_node,
        )
        self.assertIn("历史", output2)
        self.assertTrue(settled.route_ok)
        self.assertFalse(settled.had_errors)
        self.switch.assert_not_called()

    def test_manual_node_change_resets_client_log_watermark(self):
        folder = self.stack.enter_context(tempfile.TemporaryDirectory())
        path = Path(folder) / "language_server.log"
        stamp = monitor.time.strftime("%m%d %H:%M:%S", monitor.time.localtime(monitor.time.time() - 5))
        path.write_text(
            f"ERROR: STDERR E{stamp}.100000 123 errorreport.go:282] "
            "User location is not supported for the API use FAILED_PRECONDITION\n",
            encoding="utf-8",
        )
        with mock.patch.object(sys, "argv", [
            "monitor", "--current-only", "--failure-threshold", "1", "--antigravity-client-log", str(path),
        ]):
            self.args = monitor.parse_args()
        outcome, output = self.run_round(
            active_node_since=monitor.time.time() - 60.0,
            last_antigravity_node="old-node",
        )
        self.assertIn("历史", output)
        self.assertTrue(outcome.route_ok)
        self.assertFalse(outcome.had_errors)
        self.switch.assert_not_called()

    def test_antigravity_does_not_accept_unexpected_http_responses(self):
        self.args.antigravity_switch = False
        for status, content_type, body in (
            (401, "text/html", b"<html>Unauthorized</html>"),
            (401, "application/json", b'{"error":{"message":"private-data"}}'),
            (400, "application/json", b'{"error":{"code":400,"status":"FAILED_PRECONDITION"}}'),
            (403, "application/json", b'{"error":{"code":403,"status":"PERMISSION_DENIED"}}'),
            (302, "text/html", b"redirect"),
        ):
            with self.subTest(status=status, content_type=content_type):
                self.antigravity_reply(status, content_type, body)
                outcome, output = self.run_round()
                self.assertTrue(outcome.had_errors)
                self.assertIn(f"Antigravity API：未通过（HTTP {status}", output)
                self.assertNotIn("地区不支持", output)
                self.assertNotIn("private-data", output)

    def test_antigravity_reports_transport_errors_separately(self):
        self.args.antigravity_switch = False
        self.connect.return_value.connect.side_effect = TimeoutError("private-data")
        outcome, output = self.run_round()
        self.assertTrue(outcome.route_ok)
        self.assertTrue(outcome.had_errors)
        self.assertIn("Antigravity API：连接失败（TimeoutError）", output)
        self.assertNotIn("private-data", output)
        self.switch.assert_not_called()

    def test_verify_route_for_switch_rejects_candidate_when_google_region_is_blocked(self):
        with mock.patch.object(sys, "argv", ["monitor"]):
            args = monitor.parse_args()
        self.google_region_reply(200, "text/html", b'{"INNERTUBE_CONTEXT_GL":"CN"}')
        self.reply(self.trace_connection, 200, "text/plain", b"loc=US\n")
        ok, message = monitor.verify_route_for_switch(args, 7897, attempts=1)
        self.assertIs(ok, False)
        self.assertIn("Google 判定出口地区 CN 不支持 Antigravity", message)

    def test_antigravity_blocked_regions_cli_arg_validation(self):
        with mock.patch.object(sys, "argv", ["monitor", "--antigravity-blocked-regions", "cn, hk, ru"]):
            args = monitor.parse_args()
        self.assertEqual(frozenset({"CN", "HK", "RU"}), args.antigravity_blocked_regions)
        with self.assertRaises(ValueError):
            monitor.antigravity_probe.parse_blocked_regions("CN,XX")
        with self.assertRaises(ValueError):
            monitor.antigravity_probe.parse_blocked_regions("USA")

    def test_antigravity_domain_route_divergence_adds_warning(self):
        proxies = {"Google": {"type": "Selector", "now": "sg-node"}, "Other": {"type": "Selector", "now": "hk-node"}}
        configs = {"mode": "rule"}
        rules = [
            {"type": "Domain", "payload": "daily-cloudcode-pa.googleapis.com", "proxy": "Google"},
            {"type": "Domain", "payload": "aicode.googleapis.com", "proxy": "Other"},
            {"type": "Domain", "payload": "generativelanguage.googleapis.com", "proxy": "Google"},
        ]
        with mock.patch.object(
            monitor, "current_route_chain",
            side_effect=lambda _p, _c, _r, url: ["rule", "Other", "hk-node"] if "aicode" in url else ["rule", "Google", "sg-node"],
        ):
            warnings = monitor.antigravity_domain_route_warnings(proxies, configs, rules, "sg-node")
        self.assertEqual(1, len(warnings))
        self.assertIn("aicode.googleapis.com", warnings[0])
        self.assertIn("hk-node", warnings[0])

    def test_antigravity_can_be_disabled(self):
        with mock.patch.object(sys, "argv", ["monitor", "--no-antigravity-probe"]):
            self.args = monitor.parse_args()
        outcome, output = self.run_round()
        self.assertFalse(outcome.had_errors)
        self.assertNotIn("Antigravity", output)
        self.connect.assert_not_called()

    def test_healthy_route_changes_stay_compact(self):
        first, _ = self.run_round()
        self.chain.return_value = ["rule", "OpenAI", "new node"]
        changed, output = self.run_round(first.log_state)
        self.assertFalse(changed.had_errors)
        self.assertEqual(len(output.splitlines()), 1)
        self.assertIn("Codex 免登录连通性验证：通过", output)
        self.assertNotIn("protocol details", output)
        self.assertNotIn("new node", output)
        _, stable = self.run_round(changed.log_state)
        self.assertEqual(len(stable.splitlines()), 1)

    def test_failures_and_blocks_keep_details_then_clean_recovery_is_compact(self):
        for status, reason in ((False, "network failure"), (None, "401 blocked")):
            with self.subTest(status=status):
                self.probe.return_value = (status, reason)
                failed, details = self.run_round()
                self.assertTrue(failed.had_errors)
                self.assertGreater(len(details.splitlines()), 1)
                self.assertIn(reason, details)
                self.probe.return_value = (True, "recovered details")
                recovered, output = self.run_round(failed.log_state)
                self.assertFalse(recovered.had_errors)
                self.assertEqual(len(output.splitlines()), 1)
                self.assertIn("Codex 免登录连通性验证：通过", output)
                self.assertNotIn("recovered details", output)
                _, stable = self.run_round(recovered.log_state)
                self.assertEqual(len(stable.splitlines()), 1)

    def test_retry_success_keeps_failure_context_then_next_clean_round_is_compact(self):
        self.probe.side_effect = self.real_probe
        self.args.route_retries = 2
        self.args.route_retry_delay = 0
        cfg = SimpleNamespace(sse_url="https://chatgpt.com/backend-api/codex/responses", mode="network", credentials=SimpleNamespace(mode="chatgpt"))
        with mock.patch.object(monitor.codex_probe, "settings", return_value=cfg), mock.patch.object(
            monitor, "check_via_mixed_proxy", side_effect=[(False, "first connection failed"), (True, "200"), (True, "200"), (True, "200"), (True, "200")],
        ), mock.patch.object(monitor.codex_probe, "run_step", return_value=(True, "pass")):
            retried, details = self.run_round()
            self.assertTrue(retried.had_errors)
            self.assertIn("第 2/2 次成功", details)
            self.assertIn("first connection failed", details)
            clean, stable = self.run_round(retried.log_state)
            self.assertFalse(clean.had_errors)
            self.assertEqual(len(stable.splitlines()), 1)

    def test_switch_actions_are_not_hidden(self):
        self.args.failure_threshold = 1
        self.probe.return_value = (False, "connection failed")

        def switch(*_args, **_kwargs):
            monitor.log("自动切换：已切换 => replacement")
            return monitor.SwitchOutcome(route_ok=True, switched=True, source_type="owned")

        self.switch.side_effect = switch
        outcome, details = self.run_round()
        self.assertTrue(outcome.route_ok)
        self.assertTrue(outcome.had_errors)
        self.assertIn("connection failed", details)
        self.assertIn("自动切换：已切换 => replacement", details)

    def test_wait_does_not_print_or_log_countdown_and_can_stop_early(self):
        for tty in (False, True):
            with self.subTest(tty=tty), mock.patch.object(sys, "stdout", new_callable=io.StringIO) as console, mock.patch.object(
                monitor.time, "monotonic", side_effect=[0, 0, 0.2, 0.4],
            ), mock.patch.object(monitor.time, "sleep") as sleep, mock.patch.object(monitor, "log") as log:
                console.isatty = lambda: tty
                monitor.wait_for_next_check(0.4, lambda: False)
                self.assertEqual(sleep.call_count, 2)
                self.assertEqual(console.getvalue(), "")
                log.assert_not_called()
        with mock.patch.object(monitor.time, "sleep") as sleep:
            monitor.wait_for_next_check(10, lambda: True)
            sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
