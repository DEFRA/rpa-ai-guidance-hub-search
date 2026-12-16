import dataclasses
import enum


def _role_arn_prefix(account: str) -> str:
    return f"arn:aws:iam::{account}:role/"


@dataclasses.dataclass(frozen=True)
class ServiceCaller:
    name: str

    def arn(self, account: str) -> str:
        """The caller's role ARN in `account`."""
        return f"{_role_arn_prefix(account)}{self.name}"


class KnownCallers(enum.StrEnum):
    GUIDANCE_HUB_API = "rpa-ai-guidance-hub-api"
    GUIDANCE_HUB_UI = "rpa-ai-guidance-hub-ui"


CALLERS_BY_NAME: dict[str, ServiceCaller] = {
    caller.value: ServiceCaller(name=caller.value) for caller in KnownCallers
}


def get_caller_by_name(name: str) -> ServiceCaller | None:
    return CALLERS_BY_NAME.get(name)


def get_caller_by_arn(arn: str, account: str) -> ServiceCaller | None:
    """The known caller whose role in `account` is `arn`, if any."""
    prefix = _role_arn_prefix(account)

    if not arn.startswith(prefix):
        return None

    return get_caller_by_name(arn.removeprefix(prefix))
