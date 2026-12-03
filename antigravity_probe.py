"""Check the Antigravity desktop backend and Google GeoIP through Clash without signing in."""
from __future__ import annotations

import http.client
import json
import re
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Collection

from codex_probe import Deadline, ProbeError, http_chunks, open_proxy_https


MODELS_HOST = "daily-cloudcode-pa.googleapis.com"
MODELS_URL = f"https://{MODELS_HOST}/v1internal:fetchAvailableModels"
AICODE_HOST = "aicode.googleapis.com"
AICODE_URL = f"https://{AICODE_HOST}/v1alpha:fetchLicenses"
GENAI_HOST = "generativelanguage.googleapis.com"
GENAI_URL = f"https://{GENAI_HOST}/v1beta/models"
GOOGLE_REGION_HOST = "www.youtube.com"
GOOGLE_REGION_URL = f"https://{GOOGLE_REGION_HOST}/premium"
EXIT_TRACE_HOST = "www.cloudflare.com"
EXIT_TRACE_URL = f"https://{EXIT_TRACE_HOST}/cdn-cgi/trace"
LOCATION_ERROR = "User location is not supported for the API use."
LOCATION_ERROR_PREFIX = "User location is not supported for the API use"
DEFAULT_UNSUPPORTED_REGIONS = frozenset({"CN", "HK", "MO", "RU", "BY", "CU", "IR", "KP", "SY"})
DEFAULT_CLIENT_LOG = Path.home() / "Library/Logs/Antigravity/language_server.log"
CLIENT_LOG_TAIL_BYTES = 1024 * 1024
CLIENT_LOG_ENTRY = re.compile(
    r"(?m)^[^\n]*?\b[DIWEF](\d\d)(\d\d)[ \t]+(\d\d:\d\d:\d\d)\.\d+[ \t]+\d+[ \t]+\S+\.go:\d+\]"
)
ERROR_BODY = re.compile(r'\{\s*"error"\s*:')
GOOGLE_GL_PATTERN = re.compile(rb'"(?:INNERTUBE_CONTEXT_GL|GL|countryCode)"\s*:\s*"([A-Z]{2})"')
GOOGLE_CONSENT_GL_PATTERN = re.compile(r"[?&]gl=([A-Z]{2})(?:&|$)")
COUNTRY_CODE_PATTERN = re.compile(r"^[A-Z]{2}$")
INVALID_COUNTRY_CODES = frozenset({"XX", "ZZ"})


@dataclass(frozen=True)
class ClientRegionDenial:
    timestamp: float
    label: str
    summary: str
    detected_location: str = ""
    reason: str = ""


@dataclass(frozen=True)
class RegionEvaluation:
    ok: bool
    line: str
    reason: str = ""
    google_country: str = ""
    cloudflare_country: str = ""
    mismatch: bool = False


def parse_blocked_regions(raw: str | None) -> frozenset[str]:
    if raw is None:
        return DEFAULT_UNSUPPORTED_REGIONS
    cleaned: set[str] = set()
    for token in raw.split(","):
        code = token.strip().upper()
        if not code:
            continue
        if not COUNTRY_CODE_PATTERN.fullmatch(code) or code in INVALID_COUNTRY_CODES:
            raise ValueError(f"无效的地区代码：{token.strip()}")
        cleaned.add(code)
    return frozenset(cleaned)


def _valid_country(code: str | None) -> str:
    if isinstance(code, str) and COUNTRY_CODE_PATTERN.fullmatch(code) and code not in INVALID_COUNTRY_CODES:
        return code
    return ""


def describe_region_denial(error: Any) -> str | None:
    if not isinstance(error, dict):
        return None
    if (error.get("code") == 400 and error.get("status") == "FAILED_PRECONDITION"
            and error.get("message") == LOCATION_ERROR):
        return "HTTP 400 / FAILED_PRECONDITION，地区不支持"
    if error.get("code") != 403 or error.get("status") != "PERMISSION_DENIED":
        return None
    details = error.get("details")
    if not isinstance(details, list):
        return None
    for detail in details:
        if not isinstance(detail, dict) or detail.get("@type") != "type.googleapis.com/google.rpc.ErrorInfo":
            continue
        reason = detail.get("reason")
        if reason not in ("LOCATION_NOT_ELIGIBLE", "UNSUPPORTED_LOCATION"):
            continue
        metadata = detail.get("metadata")
        location = _valid_country(metadata.get("detected_location") if isinstance(metadata, dict) else None)
        region = f"detected_location={location}" if location else "检测地区未知"
        return f"HTTP 403 / {reason}，地区不支持，{region}"
    return None


def _extract_region_denial_fields(error: Any) -> tuple[str, str, str] | None:
    summary = describe_region_denial(error)
    if not summary:
        return None
    if error.get("code") == 400:
        return summary, "", "FAILED_PRECONDITION"
    details = error.get("details") if isinstance(error, dict) else None
    if isinstance(details, list):
        for detail in details:
            if not isinstance(detail, dict) or detail.get("@type") != "type.googleapis.com/google.rpc.ErrorInfo":
                continue
            reason = detail.get("reason")
            if reason in ("LOCATION_NOT_ELIGIBLE", "UNSUPPORTED_LOCATION"):
                metadata = detail.get("metadata")
                location = _valid_country(metadata.get("detected_location") if isinstance(metadata, dict) else None)
                return summary, location, str(reason)
    return summary, "", ""


def _resolve_glog_timestamp(month: str, day: str, clock: str, reference: datetime) -> float:
    hour, minute, second = (int(part) for part in clock.split(":"))
    month_i, day_i = int(month), int(day)
    for year in (reference.year, reference.year - 1):
        try:
            candidate = datetime(year, month_i, day_i, hour, minute, second)
        except ValueError:
            continue
        if candidate <= reference + timedelta(days=1):
            return candidate.timestamp()
    try:
        return datetime(reference.year, month_i, day_i, hour, minute, second).timestamp()
    except ValueError:
        return 0.0


def latest_client_region_denial(
    path: Path,
    *,
    now: datetime | None = None,
) -> tuple[ClientRegionDenial | None, str]:
    """Return the latest Antigravity client-side region refusal and status tag."""
    try:
        expanded = path.expanduser()
        if not expanded.is_file():
            return None, "missing"
        stat_result = expanded.stat()
        with expanded.open("rb") as log:
            size = log.seek(0, 2)
            log.seek(max(0, size - CLIENT_LOG_TAIL_BYTES))
            text = log.read(CLIENT_LOG_TAIL_BYTES).decode("utf-8", errors="replace")
    except (OSError, RuntimeError):
        return None, "unreadable"

    reference = now or datetime.fromtimestamp(stat_result.st_mtime)
    decoder = json.JSONDecoder()
    end = len(text)
    for entry in reversed(list(CLIENT_LOG_ENTRY.finditer(text))):
        record = text[entry.end():end]
        end = entry.start()
        month, day, clock = entry.groups()
        label = f"{month}-{day} {clock}"
        ts = _resolve_glog_timestamp(month, day, clock, reference)
        for body in ERROR_BODY.finditer(record):
            try:
                payload, _ = decoder.raw_decode(record, body.start())
            except (ValueError, RecursionError):
                continue
            fields = _extract_region_denial_fields(payload.get("error"))
            if fields is not None:
                summary, location, reason = fields
                return ClientRegionDenial(ts, label, summary, location, reason), "ok"
        if LOCATION_ERROR_PREFIX in record and "FAILED_PRECONDITION" in record:
            return ClientRegionDenial(
                ts, label, "HTTP 400 / FAILED_PRECONDITION，地区不支持", "", "FAILED_PRECONDITION",
            ), "ok"
    return None, "ok"


def client_region_status(
    path: Path,
    *,
    active_since: float | None = None,
    now: datetime | None = None,
) -> str:
    """Read the latest recorded Google refusal, marking whether it is historical or active."""
    denial, state = latest_client_region_denial(path, now=now)
    if state == "missing":
        return "Antigravity 客户端地区：日志文件不可用"
    if state == "unreadable":
        return "Antigravity 客户端地区：日志无法读取"
    if denial is None:
        return "Antigravity 客户端地区：近期日志未记录 Google 地区拒绝"
    if active_since is not None and denial.timestamp >= active_since:
        return f"Antigravity 客户端实时地区拒绝（{denial.label}，{denial.summary}，已触发当前节点熔断）"
    return f"Antigravity 客户端最近一次地区拒绝（历史 {denial.label}，{denial.summary}）"


def read_google_error(response: Any, sock: Any, deadline: Deadline) -> dict[str, Any]:
    media_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
    if media_type not in ("application/json", "text/event-stream"):
        return {}
    body = b"".join(http_chunks(response, sock, deadline))
    # A pre-stream error may be a plain JSON object with an SSE Content-Type.
    if media_type == "text/event-stream" and not body.lstrip().startswith(b"{"):
        body = b"\n".join(line[5:] for line in body.splitlines() if line.startswith(b"data:"))
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return {}
    error = data.get("error") if isinstance(data, dict) else None
    return error if isinstance(error, dict) else {}


def check(
    port: int,
    timeout: float,
    *,
    observe_connection: Callable[[str, int], None] | None = None,
) -> tuple[bool, str]:
    if not 1 <= port <= 65535:
        return False, "跳过（mixed-port 无效）"
    deadline = Deadline(timeout)
    try:
        conn, response, sock = open_proxy_https(
            MODELS_URL, port, deadline, context=ssl.create_default_context(), payload={},
            headers={
                "Accept": "application/json, text/event-stream",
                "Accept-Encoding": "identity",
                "Content-Type": "application/json",
            },
            observe_connection=observe_connection,
        )
        try:
            status = response.status
            error = read_google_error(response, sock, deadline) if status in (400, 401, 403) else {}
        finally:
            response.close()
            conn.close()
    except (OSError, http.client.HTTPException) as exc:
        return False, f"连接失败（{type(exc).__name__}）"
    except ProbeError as exc:
        return False, f"探测失败（{exc}）"

    if status == error.get("code"):
        if status == 401 and error.get("status") == "UNAUTHENTICATED":
            return True, "可达（匿名 HTTP 401，入口正常）"
        if denial := describe_region_denial(error):
            return False, f"受阻（{denial}）"
    return False, f"未通过（HTTP {status}，非预期响应）"


def trace_google_region(
    port: int,
    timeout: float,
    *,
    observe_connection: Callable[[str, int], None] | None = None,
) -> str:
    """Read Google's own GeoIP country code (GL) via an unauthenticated Google page."""
    if not 1 <= port <= 65535:
        return ""
    deadline = Deadline(timeout)
    try:
        conn, response, sock = open_proxy_https(
            GOOGLE_REGION_URL, port, deadline, context=ssl.create_default_context(),
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 Chrome/130.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-US,en;q=0.9",
                "Accept-Encoding": "identity",
                "Cookie": "SOCS=CAI",
            },
            expected_statuses=(200, 302, 303),
            observe_connection=observe_connection,
        )
        try:
            if response.status in (302, 303):
                location = response.getheader("Location") or ""
                match = GOOGLE_CONSENT_GL_PATTERN.search(location)
                return _valid_country(match.group(1) if match else None)
            media_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if media_type not in ("text/html", "application/json"):
                return ""
            overlap = b""
            for chunk in http_chunks(response, sock, deadline):
                window = overlap + chunk
                match = GOOGLE_GL_PATTERN.search(window)
                if match:
                    return _valid_country(match.group(1).decode("ascii"))
                overlap = window[-256:]
            return ""
        finally:
            response.close()
            conn.close()
    except (OSError, http.client.HTTPException, ProbeError):
        return ""


def trace_exit_region(
    port: int,
    timeout: float,
    *,
    observe_connection: Callable[[str, int], None] | None = None,
) -> str:
    """Read the country code for this request's egress from Cloudflare Trace."""
    if not 1 <= port <= 65535:
        return ""
    deadline = Deadline(timeout)
    try:
        conn, response, sock = open_proxy_https(
            EXIT_TRACE_URL, port, deadline, context=ssl.create_default_context(),
            headers={"Accept": "text/plain", "Accept-Encoding": "identity"},
            expected_statuses=(200,), observe_connection=observe_connection,
        )
        try:
            media_type = response.getheader("Content-Type", "").split(";")[0].strip().lower()
            if media_type != "text/plain":
                return ""
            body = b"".join(http_chunks(response, sock, deadline))
        finally:
            response.close()
            conn.close()
    except (OSError, http.client.HTTPException, ProbeError):
        return ""

    countries = re.findall(rb"(?m)^loc=([A-Z]{2})\r?$", body)
    if len(countries) == 1:
        return _valid_country(countries[0].decode("ascii"))
    return ""


def evaluate_region(
    google_country: str,
    cloudflare_country: str,
    *,
    api_node: str = "",
    google_node: str = "",
    cloudflare_node: str = "",
    blocked_regions: Collection[str] = DEFAULT_UNSUPPORTED_REGIONS,
    isolated_candidate: bool = False,
    extra_warnings: list[str] | None = None,
) -> RegionEvaluation:
    """Evaluate Antigravity region eligibility using Google GeoIP first, Cloudflare second."""
    google_code = _valid_country(google_country)
    cf_code = _valid_country(cloudflare_country)
    blocked = {c.upper() for c in blocked_regions}

    google_diverged = bool(not isolated_candidate and api_node and google_node and google_node != api_node)
    cf_diverged = bool(not isolated_candidate and api_node and cloudflare_node and cloudflare_node != api_node)

    parts: list[str] = []
    if google_code:
        parts.append(f"Google {google_code}")
    else:
        parts.append("Google 未测得")
    if cf_code:
        parts.append(f"Cloudflare {cf_code}")
    else:
        parts.append("Cloudflare 未测得")

    notes: list[str] = []
    if isolated_candidate:
        notes.append("候选单节点直测")
    elif api_node:
        if google_code and google_node == api_node and (not cf_code or cloudflare_node == api_node):
            notes.append(f"与 Antigravity 同节点 {api_node}")
        else:
            if google_diverged:
                notes.append(f"Google 检测节点 {google_node} 与 Antigravity 节点 {api_node} 不同，不用于判定")
            elif google_code and google_node == api_node:
                notes.append(f"Google 与 Antigravity 同节点 {api_node}")
            elif google_code:
                notes.append("Google 未核对节点")
            if cf_diverged:
                notes.append(f"Cloudflare 检测节点 {cloudflare_node}，Antigravity 节点 {api_node}")
            elif cf_code and cloudflare_node == api_node and not (google_code and google_node == api_node):
                notes.append(f"Cloudflare 与 Antigravity 同节点 {api_node}")
            elif cf_code and not cf_node_matches(cloudflare_node, api_node):
                notes.append("Cloudflare 未核对节点")
    elif google_code or cf_code:
        notes.append("未核对 Antigravity 节点")

    mismatch = bool(
        google_code and cf_code and google_code != cf_code
        and not google_diverged and not cf_diverged
    )
    if mismatch:
        notes.append("Google 与 Cloudflare 地区不一致，疑似 Google IP 送中或双栈分流差异")

    ok = True
    reason = ""
    if google_code and not google_diverged:
        if google_code in blocked:
            ok = False
            reason = f"Google 判定出口地区 {google_code} 不支持 Antigravity"
            notes.append(f"地区不支持：{google_code}")
    elif cf_code and not cf_diverged:
        if cf_code in blocked:
            ok = False
            reason = f"Cloudflare 判定出口地区 {cf_code} 不支持 Antigravity"
            notes.append(f"地区不支持：{cf_code}")

    if extra_warnings:
        notes.extend(extra_warnings)

    line = "出口地区：" + " / ".join(parts)
    if notes:
        line += "（" + "；".join(notes) + "）"
    return RegionEvaluation(
        ok=ok,
        line=line,
        reason=reason,
        google_country=google_code,
        cloudflare_country=cf_code,
        mismatch=mismatch,
    )


def cf_node_matches(cf_node: str, api_node: str) -> bool:
    return bool(cf_node and api_node and cf_node == api_node)


def check_candidate(
    port: int,
    timeout: float,
    *,
    blocked_regions: Collection[str] = DEFAULT_UNSUPPORTED_REGIONS,
) -> tuple[bool, str]:
    """Run Antigravity API + Google GeoIP + Cloudflare check against an isolated candidate port."""
    api_ok, api_message = check(port, timeout)
    if not api_ok:
        return False, f"Antigravity API {api_message}"
    google_country = trace_google_region(port, timeout)
    cf_country = trace_exit_region(port, timeout)
    evaluation = evaluate_region(
        google_country,
        cf_country,
        blocked_regions=blocked_regions,
        isolated_candidate=True,
    )
    if not evaluation.ok:
        return False, f"Antigravity {evaluation.reason}（{evaluation.line}）"
    region_tag = google_country or cf_country or "未知"
    return True, f"Antigravity 可达（地区={region_tag}）"
