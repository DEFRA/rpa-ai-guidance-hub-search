from app.entrypoints.http.auth import callers

ACCOUNT = "111122223333"


class TestServiceCaller:
    def test_arn_is_the_role_in_the_account(self):
        caller = callers.ServiceCaller(name="test-service")

        assert caller.arn(ACCOUNT) == "arn:aws:iam::111122223333:role/test-service"


class TestKnownCallers:
    def test_only_the_hub_api_and_ui_are_callers(self):
        assert set(callers.CALLERS_BY_NAME) == {
            "rpa-ai-guidance-hub-api",
            "rpa-ai-guidance-hub-ui",
        }


class TestLookupByName:
    def test_unknown_caller_returns_none(self):
        assert callers.get_caller_by_name("unknown-service") is None


class TestLookupByArn:
    def test_existing_caller(self):
        caller = callers.get_caller_by_arn(
            "arn:aws:iam::111122223333:role/rpa-ai-guidance-hub-api", ACCOUNT
        )

        assert caller is not None
        assert caller.name == "rpa-ai-guidance-hub-api"

    def test_wrong_account_returns_none(self):
        caller = callers.get_caller_by_arn(
            "arn:aws:iam::999999999999:role/rpa-ai-guidance-hub-api", ACCOUNT
        )

        assert caller is None

    def test_unknown_caller_returns_none(self):
        caller = callers.get_caller_by_arn(
            "arn:aws:iam::111122223333:role/unknown-service", ACCOUNT
        )

        assert caller is None
