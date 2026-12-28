"""Client for the local Ollama HTTP API."""
import logging

import httpx

log = logging.getLogger(__name__)


class OllamaUnavailable(Exception):
    """Ollama cannot be reached, timed out, or does not have the model."""


class OllamaTimeout(Exception):
    """The model took too long on one email. Others may still work."""


class OllamaClient:
    def __init__(self, base_url: str, *, timeout: float, threads: int, num_ctx: int,
                 transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url, transport=transport,
                                  timeout=httpx.Timeout(timeout, connect=5))
        self._options = {"temperature": 0, "num_ctx": num_ctx, "num_predict": 400,
                         "num_thread": threads}

    def _post(self, path: str, body: dict) -> dict:
        try:
            response = self._http.post(path, json=body)
            response.raise_for_status()
            return response.json()
        except httpx.ReadTimeout as error:
            raise OllamaTimeout("the model took too long") from error
        except (httpx.HTTPError, ValueError) as error:
            raise OllamaUnavailable(f"Ollama request failed: {type(error).__name__}") from error

    def chat_json(self, model: str, messages: list[dict], schema: dict) -> str:
        reply = self._post("/api/chat", {
            "model": model, "messages": messages, "format": schema, "stream": False,
            "keep_alive": "5m", "options": self._options})
        return reply.get("message", {}).get("content", "")

    def unload(self, model: str) -> None:
        """Give the model's 2 GB of memory back between syncs."""
        try:
            self._post("/api/generate", {"model": model, "keep_alive": 0})
        except (OllamaUnavailable, OllamaTimeout) as error:
            log.info("could not unload the model: %s", error)

    def models(self) -> list[str]:
        try:
            response = self._http.get("/api/tags", timeout=5)
            response.raise_for_status()
            return sorted(m["name"] for m in response.json().get("models", []))
        except (httpx.HTTPError, ValueError, KeyError) as error:
            raise OllamaUnavailable("Ollama is not reachable") from error
