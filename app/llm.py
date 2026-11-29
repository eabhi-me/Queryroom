import ipaddress
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import SecretStr


Provider = Literal["openai", "gemini", "ollama", "compatible"]
PROVIDER_NAMES = {
    "openai": "OpenAI",
    "gemini": "Google Gemini",
    "ollama": "Ollama",
    "compatible": "The configured model server",
}
BUILTIN_URLS = {
    "openai": "https://api.openai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
}


@dataclass(frozen=True)
class ModelTarget:
    provider: Provider
    model: str
    api_key: SecretStr | None
    base_url: str


class ProviderStatusError(Exception):
    def __init__(self, status_code: int, code: str | None):
        super().__init__("Model server rejected the request")
        self.status_code = status_code
        self.code = code


def normalize_endpoint(value: str) -> str:
    try:
        url = httpx.URL(value.strip())
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError("Enter a valid HTTP or HTTPS API base URL.") from exc
    if (
        url.scheme not in {"http", "https"} or not url.host or url.userinfo
        or any(marker in value for marker in ("?", "#", "\\")) or any(char.isspace() for char in value.strip())
    ):
        raise ValueError("Enter an HTTP or HTTPS base URL without credentials, a query, or a fragment.")
    host = url.host.rstrip(".").lower()
    if host in {"metadata.google.internal", "metadata", "instance-data"}:
        raise ValueError("Use the model server address.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address and (address.is_link_local or address.is_unspecified or address.is_multicast):
        raise ValueError("Use the model server address.")
    return str(url).rstrip("/").removesuffix("/chat/completions").rstrip("/")


def provider_error_code(response: httpx.Response) -> str | None:
    try:
        payload = response.json()
    except ValueError:
        return None
    if isinstance(payload, list) and payload:
        payload = payload[0]
    if isinstance(payload, dict):
        details = payload.get("error")
        if isinstance(details, dict) and isinstance(details.get("code"), str):
            return details["code"]
    return None


async def compatible_completion(target: ModelTarget, messages: list[dict]) -> str:
    headers = {}
    if target.api_key:
        headers["Authorization"] = "Bearer " + target.api_key.get_secret_value()
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5), follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            target.base_url + "/chat/completions",
            json={"model": target.model, "messages": messages, "stream": False},
            headers=headers,
        )
        if not response.is_success:
            raise ProviderStatusError(response.status_code, provider_error_code(response))
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (ValueError, KeyError, TypeError, IndexError) as exc:
        raise ValueError("The model server response was not a chat completion") from exc
    if not isinstance(content, str):
        raise ValueError("The model did not return a text response")
    return content
