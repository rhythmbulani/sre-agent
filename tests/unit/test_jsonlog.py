import json
import logging

from common.jsonlog import JsonFormatter


def test_log_line_is_json_with_service_and_extra_fields():
    record = logging.makeLogRecord(
        {
            "msg": "payments call failed",
            "levelname": "ERROR",
            "levelno": 40,
            "error": "ConnectError: refused",
        }
    )
    line = json.loads(JsonFormatter("orders").format(record))
    assert line["service"] == "orders"
    assert line["level"] == "ERROR"
    assert line["msg"] == "payments call failed"
    assert line["error"] == "ConnectError: refused"
    assert "ts" in line
