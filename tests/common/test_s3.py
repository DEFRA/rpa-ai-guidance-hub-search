from unittest import mock
from unittest.mock import MagicMock

import boto3
import pytest
from botocore import exceptions as botocore_exceptions

from app.common import s3
from app.entrypoints import queue_consumers
from app.internal_guidance.index import builds


class TestGetS3Client:
    def test_creates_working_client_against_configured_endpoint_and_region(
        self, monkeypatch
    ):
        monkeypatch.setattr(s3, "client", None)
        mock_config = MagicMock()
        mock_config.floci_endpoint_url = "http://floci:4566"
        mock_config.aws_region = "eu-west-2"

        mock_boto3_client = MagicMock()
        monkeypatch.setattr(boto3, "client", mock_boto3_client)

        client = s3.get_s3_client(mock_config)

        assert client is mock_boto3_client.return_value
        mock_boto3_client.assert_called_once_with(
            "s3",
            endpoint_url="http://floci:4566",
            region_name="eu-west-2",
            config=mock.ANY,
        )

    def test_passes_none_endpoint_when_unconfigured(self, monkeypatch):
        """No floci_endpoint_url: falls through to default endpoint resolution."""
        monkeypatch.setattr(s3, "client", None)
        mock_config = MagicMock()
        mock_config.floci_endpoint_url = None
        mock_config.aws_region = "eu-west-2"

        mock_boto3_client = MagicMock()
        monkeypatch.setattr(boto3, "client", mock_boto3_client)

        client = s3.get_s3_client(mock_config)

        assert client is mock_boto3_client.return_value
        mock_boto3_client.assert_called_once_with(
            "s3",
            endpoint_url=None,
            region_name="eu-west-2",
            config=mock.ANY,
        )

    def test_returns_existing_cached_singleton_instance(self, monkeypatch):
        sentinel_client = object()
        monkeypatch.setattr(s3, "client", sentinel_client)

        result = s3.get_s3_client(MagicMock())

        assert result is sentinel_client

    def test_bounds_each_call_by_half_a_web_request_with_one_retry(self, monkeypatch):
        """The UI waits 5 seconds for this service; one S3 call gets half of that
        to connect and half to answer, and one retry."""
        monkeypatch.setattr(s3, "client", None)
        mock_config = MagicMock()
        mock_config.floci_endpoint_url = None
        mock_config.aws_region = "eu-west-2"
        mock_boto3_client = MagicMock()
        monkeypatch.setattr(boto3, "client", mock_boto3_client)

        s3.get_s3_client(mock_config)

        config = mock_boto3_client.call_args.kwargs["config"]
        assert config.connect_timeout == 2.5
        assert config.read_timeout == 2.5
        assert config.retries == {"total_max_attempts": 2, "mode": "standard"}
        assert config.max_pool_connections == s3.MAX_POOL_CONNECTIONS


class TestPoolSize:
    def test_holds_every_call_ingestion_can_make_at_once(self):
        """Each document being prepared makes one call at a time; builds move
        `TRANSFER_CONCURRENCY` files at once. Past the pool, urllib3 throws
        connections away ("Connection pool is full")."""
        most_at_once = queue_consumers.PREPARE_CONCURRENCY + builds.TRANSFER_CONCURRENCY

        assert most_at_once < s3.MAX_POOL_CONNECTIONS


def _client_error(code):
    return botocore_exceptions.ClientError({"Error": {"Code": code}}, "GetObject")


class TestIsAccessDenied:
    @pytest.mark.parametrize("code", ["AccessDenied", "403"])
    def test_recognises_a_refusal(self, code):
        assert s3.is_access_denied(_client_error(code))

    @pytest.mark.parametrize("code", ["NoSuchKey", "SlowDown"])
    def test_ignores_anything_else(self, code):
        assert not s3.is_access_denied(_client_error(code))
