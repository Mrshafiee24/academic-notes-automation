"""Local-only provider contract with explicit capability and failure metadata."""

from dataclasses import dataclass
from time import monotonic
from typing import Protocol


class ProviderError(RuntimeError):
    """Provider execution failed; messages must not contain private input."""

    retryable = True


class ProviderContextError(ProviderError):
    retryable = False


class ProviderInputRequired(ProviderError):
    retryable = False


class ProviderExecutionError(ProviderError):
    retryable = False


class ProviderTimeout(ProviderError):
    pass


@dataclass(frozen=True)
class Capabilities:
    name: str
    external: bool
    assisted: bool
    budget_unit: str = "UTF-8 bytes"


@dataclass(frozen=True)
class Request:
    prompt: str
    source: str
    marker: str
    context_bytes: int
    output_reserve_bytes: int
    timeout_seconds: int

    def payload(self) -> str:
        return self.prompt + "\n\nSOURCE DATA (JSON string)\n" + self.source

    def check_budget(self) -> None:
        if (type(self.context_bytes) is not int or type(self.output_reserve_bytes) is not int
                or not 0 < self.output_reserve_bytes < self.context_bytes
                or type(self.timeout_seconds) is not int or self.timeout_seconds <= 0):
            raise ProviderContextError("Invalid request limits")
        if len(self.payload().encode("utf-8")) + self.output_reserve_bytes > self.context_bytes:
            raise ProviderContextError("Request exceeds configured context budget")


@dataclass(frozen=True)
class Result:
    markdown: str
    metadata: dict


class Provider(Protocol):
    capabilities: Capabilities

    def generate(self, request: Request) -> Result:
        ...


class MockProvider:
    capabilities = Capabilities("mock", False, False)

    def generate(self, request: Request) -> Result:
        request.check_budget()
        # A reproducible fixture, not an academic summarizer. Indent original
        # source as code to preserve literal Markdown/math without interpreting it.
        import json

        started = monotonic()
        text = json.loads(request.source)
        body = "Mock source excerpt (not academic notes).\n\n" + "\n".join(
            "    " + line for line in text.split("\n"))
        output = body + "\n\n" + request.marker
        if monotonic() - started > request.timeout_seconds:
            raise ProviderTimeout("Local provider exceeded timeout")
        return Result(output, {"provider": "mock", "implementation": "fixture-v1",
                               "academic_correctness": "not_assessed"})


class ManualProvider:
    capabilities = Capabilities("manual", False, True)

    def generate(self, request: Request) -> Result:
        request.check_budget()
        raise ProviderInputRequired("Manual provider requires explicit response import")


def provider_for(name: str) -> Provider:
    if name == "mock":
        return MockProvider()
    if name == "manual":
        return ManualProvider()
    raise ValueError("Unsupported generation provider")
