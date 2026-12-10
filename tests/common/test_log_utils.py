import json
import logging
import pathlib
import sys
import threading

import pytest

from app.common import log_events, log_utils

ROOT = pathlib.Path(__file__).parent.parent.parent


def test_extra_fields_filter_with_all_context(mocker):
    mock_trace_id = mocker.patch("app.common.tracing.ctx_trace_id")
    mock_request = mocker.patch("app.common.tracing.ctx_request")
    mock_response = mocker.patch("app.common.tracing.ctx_response")

    # Set context values
    mock_trace_id.get.return_value = "test-trace-id"
    mock_request.get.return_value = {"path": "/test", "method": "GET"}
    mock_response.get.return_value = {"status_code": 200}

    # Create a log record
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="test message",
        args=(),
        exc_info=None,
    )

    log_filter = log_utils.ExtraFieldsFilter()
    result = log_filter.filter(record)

    # Assertions
    assert result is True
    assert record.trace == {"id": "test-trace-id"}
    assert record.url == {"path": "/test"}
    assert record.http == {
        "request": {"method": "GET"},
        "response": {"status_code": 200},
    }


def test_extra_fields_filter_with_no_context(mocker):
    mock_trace_id = mocker.patch("app.common.tracing.ctx_trace_id")
    mock_request = mocker.patch("app.common.tracing.ctx_request")
    mock_response = mocker.patch("app.common.tracing.ctx_response")

    mock_trace_id.get.return_value = None
    mock_request.get.return_value = None
    mock_response.get.return_value = None

    # Create a log record
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="test message",
        args=(),
        exc_info=None,
    )

    log_filter = log_utils.ExtraFieldsFilter()
    result = log_filter.filter(record)

    assert result is True
    assert not hasattr(record, "trace")
    assert not hasattr(record, "url")
    assert not hasattr(record, "http")


def test_endpoint_filter_blocks_matching_path():
    filter_path = "/health"
    log_filter = log_utils.EndpointFilter(path=filter_path)

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg=f"GET {filter_path} HTTP/1.1",
        args=(),
        exc_info=None,
    )

    assert log_filter.filter(record) is False


def test_endpoint_filter_allows_non_matching_path():
    filter_path = "/health"
    log_filter = log_utils.EndpointFilter(path=filter_path)

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="GET /api/users HTTP/1.1",
        args=(),
        exc_info=None,
    )

    assert log_filter.filter(record) is True


def _access_record(path: str, name: str = "uvicorn.access") -> logging.LogRecord:
    return logging.LogRecord(
        name=name,
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:5000", "GET", path, "1.1", 200),
        exc_info=None,
    )


def _raised() -> tuple[type[BaseException], BaseException, object]:
    try:
        msg = "boom"
        raise ValueError(msg)
    except ValueError as error:
        return type(error), error, error.__traceback__


def _unconfigured(mocker):
    """Hide the root handlers and stub out both ways of configuring logging."""
    mocker.patch.object(logging.getLogger(), "handlers", [])
    dict_config = mocker.patch.object(logging.config, "dictConfig")
    basic_config = mocker.patch.object(logging, "basicConfig")
    return dict_config, basic_config


def _dev_record(**extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        "app.search", logging.WARNING, __file__, 1, "Could not read content", (), None
    )
    record.__dict__.update(extra)
    return record


class TestAccessLogQueryFilter:
    def test_drops_the_query_string(self):
        record = _access_record("/v1/search?q=Jo+Bloggs&limit=5")

        result = log_utils.AccessLogQueryFilter().filter(record)

        assert result.getMessage() == '127.0.0.1:5000 - "GET /v1/search HTTP/1.1" 200'

    def test_leaves_the_original_record_untouched(self):
        record = _access_record("/v1/search?q=Jo")

        log_utils.AccessLogQueryFilter().filter(record)

        assert record.args is not None
        assert record.args[2] == "/v1/search?q=Jo"

    def test_keeps_a_path_without_a_query(self):
        record = _access_record("/v1/search")

        assert log_utils.AccessLogQueryFilter().filter(record) is record

    def test_ignores_other_loggers(self):
        record = _access_record("/v1/search?q=Jo", name="app")

        assert log_utils.AccessLogQueryFilter().filter(record) is record

    def test_ignores_records_without_the_access_args(self):
        record = logging.LogRecord(
            name="uvicorn.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=10,
            msg="%s",
            args=("q=Jo",),
            exc_info=None,
        )

        assert log_utils.AccessLogQueryFilter().filter(record) is record

    def test_strips_the_emitted_line(self, capsys):
        handler = logging.StreamHandler(sys.stdout)
        handler.addFilter(log_utils.AccessLogQueryFilter())

        handler.handle(_access_record("/v1/search?q=Jo+Bloggs"))

        assert capsys.readouterr().out == (
            '127.0.0.1:5000 - "GET /v1/search HTTP/1.1" 200\n'
        )


class TestLogConfigs:
    @pytest.mark.parametrize("name", ["logging.json", "logging-dev.json"])
    def test_strip_the_access_log_query(self, name):
        config = json.loads((ROOT / name).read_text())

        handler_filters = config["handlers"]["console"]["filters"]

        assert any(
            config["filters"][filter_name]["()"]
            == "app.common.log_utils.AccessLogQueryFilter"
            for filter_name in handler_filters
        )

    @pytest.mark.parametrize("name", ["logging.json", "logging-dev.json"])
    def test_add_the_trace_id(self, name):
        """Log calls leave the trace id to this filter, so without it a line has none."""
        config = json.loads((ROOT / name).read_text())

        handler_filters = config["handlers"]["console"]["filters"]

        assert any(
            config["filters"][filter_name]["()"]
            == "app.common.log_utils.ExtraFieldsFilter"
            for filter_name in handler_filters
        )

    @pytest.mark.parametrize("name", ["logging.json", "logging-dev.json"])
    def test_keep_the_metrics_library_to_warnings(self, name):
        """It logs two INFO lines for every metric it sends."""
        config = json.loads((ROOT / name).read_text())

        assert config["loggers"]["aws_embedded_metrics"]["level"] == "WARNING"

    def test_dev_config_uses_the_dev_formatter(self):
        """Or local lines lose their `event` and trace id, which `extra=` carries."""
        config = json.loads((ROOT / "logging-dev.json").read_text())

        assert config["formatters"]["dev"]["()"] == "app.common.log_utils.DevFormatter"


class TestUncaughtExceptions:
    def test_uncaught_exception_is_logged_with_traceback(self, caplog):
        exc_type, exc_value, tb = _raised()

        with caplog.at_level(logging.ERROR):
            log_utils._log_uncaught(exc_type, exc_value, tb)  # type: ignore[arg-type]

        record = caplog.records[-1]

        assert record.levelno == logging.ERROR
        assert record.exc_info == (exc_type, exc_value, tb)
        assert record.event == {  # type: ignore[attr-defined]
            "kind": "event",
            "category": "process",
            "type": "error",
            "action": "uncaught_exception",
            "outcome": "failure",
        }

    def test_uncaught_thread_exception_is_logged_with_traceback(self, caplog):
        exc_type, exc_value, tb = _raised()
        args = threading.ExceptHookArgs(
            (exc_type, exc_value, tb, threading.current_thread())
        )

        with caplog.at_level(logging.ERROR):
            log_utils._log_uncaught_in_thread(args)

        record = caplog.records[-1]

        assert record.levelno == logging.ERROR
        assert record.exc_info == (exc_type, exc_value, tb)

    def test_install_excepthooks_replaces_the_defaults(self, mocker):
        mocker.patch.object(sys, "excepthook", sys.excepthook)
        mocker.patch.object(threading, "excepthook", threading.excepthook)

        log_utils.install_excepthooks()

        assert sys.excepthook is log_utils._log_uncaught
        assert threading.excepthook is log_utils._log_uncaught_in_thread

    def test_keyboard_interrupt_goes_to_the_default_hook(self, mocker, caplog):
        default_hook = mocker.patch.object(sys, "__excepthook__")
        error = KeyboardInterrupt()

        with caplog.at_level(logging.ERROR):
            log_utils._log_uncaught(KeyboardInterrupt, error, None)

        default_hook.assert_called_once_with(KeyboardInterrupt, error, None)
        assert caplog.records == []

    def test_thread_ending_with_system_exit_is_not_logged(self, caplog):
        args = threading.ExceptHookArgs(
            (SystemExit, SystemExit(), None, threading.current_thread())
        )

        with caplog.at_level(logging.ERROR):
            log_utils._log_uncaught_in_thread(args)

        assert caplog.records == []

    def test_thread_hook_without_an_exception_is_not_logged(self, caplog):
        args = threading.ExceptHookArgs((SystemExit, None, None, None))

        with caplog.at_level(logging.ERROR):
            log_utils._log_uncaught_in_thread(args)

        assert caplog.records == []


class TestConfigureLogging:
    def test_leaves_existing_config_alone(self, mocker):
        mocker.patch.object(logging.getLogger(), "handlers", [logging.NullHandler()])
        dict_config = mocker.patch.object(logging.config, "dictConfig")
        basic_config = mocker.patch.object(logging, "basicConfig")

        log_utils.configure_logging()

        dict_config.assert_not_called()
        basic_config.assert_not_called()

    def test_applies_log_config(self, mocker, monkeypatch, tmp_path):
        dict_config, basic_config = _unconfigured(mocker)
        config = {"version": 1}
        path = tmp_path / "logging.json"
        path.write_text(json.dumps(config))
        monkeypatch.setenv("LOG_CONFIG", str(path))

        log_utils.configure_logging()

        dict_config.assert_called_once_with(config)
        basic_config.assert_not_called()

    def test_without_log_config_uses_basic_config(self, mocker, monkeypatch):
        dict_config, basic_config = _unconfigured(mocker)
        monkeypatch.delenv("LOG_CONFIG", raising=False)

        log_utils.configure_logging()

        dict_config.assert_not_called()
        basic_config.assert_called_once_with(level=logging.INFO)

    def test_falls_back_when_log_config_is_missing(self, mocker, monkeypatch, tmp_path):
        _, basic_config = _unconfigured(mocker)
        logger = mocker.patch.object(log_utils, "_logger")
        monkeypatch.setenv("LOG_CONFIG", str(tmp_path / "missing.json"))

        log_utils.configure_logging()

        basic_config.assert_called_once_with(level=logging.INFO)
        logger.exception.assert_called_once()

    def test_falls_back_when_log_config_is_invalid(self, mocker, monkeypatch, tmp_path):
        _, basic_config = _unconfigured(mocker)
        mocker.patch.object(log_utils, "_logger")
        path = tmp_path / "logging.json"
        path.write_text("not json")
        monkeypatch.setenv("LOG_CONFIG", str(path))

        log_utils.configure_logging()

        basic_config.assert_called_once_with(level=logging.INFO)


class TestDevFormatter:
    def test_writes_each_extra_field_after_the_message(self):
        formatter = log_utils.DevFormatter("%(levelname)s - %(name)s - %(message)s")
        record = _dev_record(
            **log_events.failure(
                "content_unreadable", reference="v-1", reason="missing"
            ),
            trace={"id": "t-1"},
        )

        assert formatter.format(record) == (
            "WARNING - app.search - Could not read content | "
            'event={"action": "content_unreadable", "outcome": "failure", '
            '"reference": "v-1", "reason": "missing"} trace={"id": "t-1"}'
        )

    def test_writes_a_line_without_extra_fields_as_it_is(self):
        formatter = log_utils.DevFormatter("%(levelname)s - %(message)s")

        assert formatter.format(_dev_record()) == "WARNING - Could not read content"
