import httpx

from planner.config import Settings


class ModelError(Exception):
    def __init__(self, message: str, retryable: bool = False):
        super().__init__(message)
        self.retryable = retryable


class ChatClient:
    def __init__(self, settings: Settings, transport=None):
        self.settings = settings
        self.transport = transport

    @property
    def ready(self):
        return bool(self.settings.llm_api_key.get_secret_value().strip())

    def complete(self, messages, tools):
        url = f"{str(self.settings.llm_base_url).rstrip('/')}/chat/completions"
        try:
            with httpx.Client(timeout=self.settings.llm_timeout_seconds, transport=self.transport) as client:
                response = client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.settings.llm_api_key.get_secret_value().strip()}"},
                    json={"model": self.settings.llm_model, "messages": messages, "tools": tools, "tool_choice": "auto"},
                )
        except httpx.RequestError as error:
            raise ModelError("Сбой сети или истекло время ожидания ответа модели.", retryable=True) from error

        if response.status_code in (401, 403):
            raise ModelError("Провайдер отклонил авторизацию. Проверьте ключ и доступ к модели.")
        if response.status_code == 404:
            raise ModelError("Провайдер не нашёл модель или адрес API. Проверьте LLM_MODEL и LLM_BASE_URL.")
        if response.status_code in (408, 429) or response.status_code >= 500:
            raise ModelError(f"Провайдер временно недоступен или ограничил запросы (HTTP {response.status_code}).", retryable=True)
        if not response.is_success:
            raise ModelError(f"Запрос к модели отклонён (HTTP {response.status_code}).")

        try:
            message = response.json()["choices"][0]["message"]
            calls = message.get("tool_calls") or []
            if not isinstance(calls, list) or any(
                not isinstance(call["id"], str)
                or not isinstance(call["function"]["name"], str)
                or not isinstance(call["function"]["arguments"], str)
                for call in calls
            ):
                raise TypeError("invalid tool calls")
            return {"role": "assistant", "content": message.get("content"), **({"tool_calls": calls} if calls else {})}
        except (ValueError, TypeError, AttributeError, KeyError, IndexError) as error:
            raise ModelError("Провайдер вернул ответ в неподдерживаемом формате.") from error
