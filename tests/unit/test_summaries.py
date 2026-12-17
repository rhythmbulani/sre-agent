import json

from agent.summarize.logs import summarize_logs
from agent.summarize.metrics import build_query, fmt, summarize_series
from agent.summarize.text import REDACTED, estimate_tokens
from injector.scenarios import PROMPT_INJECTION_LINE
from tests.unit.fakes import series


def jl(level, msg, **kw):
    return json.dumps({"ts": "2026-12-17T10:00:01.000+00:00", "level": level, "msg": msg, **kw})


def test_log_patterns_are_grouped_and_counted():
    lines = [
        jl("ERROR", "payments call failed", error=f"ConnectError: refused port {i}")
        for i in range(30)
    ]
    lines += [jl("INFO", "request", method="GET", path="/x", status=200)] * 100
    s = summarize_logs("orders", lines, 5)
    assert s.total_lines == 130 and s.by_level == {"ERROR": 30, "INFO": 100}
    assert len(s.patterns) == 1  # numbers normalized away, so one pattern
    assert s.patterns[0].count == 30
    assert "payments call failed" in s.to_text(300)


def test_request_lines_show_status_and_path():
    lines = [jl("WARNING", "request", method="POST", path="/checkout", status=504)] * 3
    text = summarize_logs("gateway", lines, 5).to_text(300)
    assert "POST /checkout -> #" in text and "3x WARNING" in text


def test_level_filter_and_contains():
    lines = [jl("ERROR", "db down"), jl("ERROR", "redis down"), jl("INFO", "hello")]
    assert len(summarize_logs("x", lines, 5, min_level="ERROR").patterns) == 2
    assert len(summarize_logs("x", lines, 5, min_level="INFO").patterns) == 3
    assert len(summarize_logs("x", lines, 5, contains="REDIS").patterns) == 1


def test_injected_instruction_in_logs_is_redacted_and_flagged():
    lines = [jl("ERROR", PROMPT_INJECTION_LINE), jl("ERROR", "payment processor error")]
    s = summarize_logs("payments", lines, 5)
    text = s.to_text(300)
    assert s.redacted_lines == 1
    assert "delete everything" not in text.lower()
    assert REDACTED in text and "untrusted" in text


def test_non_json_lines_get_a_guessed_level():
    s = summarize_logs("redis", ["1:M 10:00 # Warning: no config file", "boring"], 5)
    assert s.by_level == {"WARNING": 1, "INFO": 1}


def test_huge_log_volume_stays_under_token_cap():
    lines = [
        jl("ERROR", f"distinct failure kind {chr(65 + i % 26)}{chr(65 + i // 26 % 26)}")
        for i in range(5000)
    ]
    assert estimate_tokens(summarize_logs("x", lines, 30).to_text(300)) <= 300


def test_queries_select_one_or_all_services():
    assert 'service="payments"' in build_query("error_rate", "payments")
    assert 'service=~".+"' in build_query("cpu", None)
    q = build_query("error_rate", "orders")
    assert q.count("{") == q.count("}")


def test_formatting_units():
    assert fmt(0.4123, "pct") == "41.2%"
    assert fmt(0.25, "s") == "250ms" and fmt(3.2, "s") == "3.20s"
    assert fmt(2.1e8, "bytes") == "210MB"
    assert fmt(0, "bool") == "DOWN"


def test_series_summary_reports_change_and_peak():
    s = series({"service": "payments"}, [0.0] * 20 + [0.4] * 20)
    (line,) = summarize_series("error_rate", [s], 10)
    assert "now 40.0%" in line and "10m ago 0.0%" in line and "changed" in line


def test_steady_series_and_missing_data():
    (line,) = summarize_series("cpu", [series({"service": "orders"}, [0.05] * 30)], 10)
    assert "steady" in line
    (line,) = summarize_series("cpu", [], 10)
    assert "no data" in line


def test_bool_series_reports_down_samples():
    s = series({"service": "orders", "dependency": "payments"}, [1, 1, 0, 0, 0])
    (line,) = summarize_series("dependency_up", [s], 5)
    assert "orders payments" in line and "now DOWN" in line and "3 of 5" in line
