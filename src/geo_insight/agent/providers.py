import json
from http.client import HTTPException
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from geo_insight.agent.models import ModelReply, ModelRequest, SuggestedTool


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _ChatCompletionsProvider:
    is_external = True

    def __init__(self, endpoint: str, api_key: str) -> None:
        if not api_key:
            raise ValueError("Provider credentials are not configured")
        self.endpoint = endpoint
        self._api_key = api_key

    def invoke(self, request: ModelRequest, *, timeout: float) -> ModelReply:
        payload = {
            "model": request.model,
            "messages": [{"role": "user", "content": request.text}],
            **self.nonthinking_options,
            "stream": False,
            "max_tokens": request.max_output_tokens,
        }
        if isinstance(self, DashScopeProvider) and request.model.startswith("deepseek-"):
            payload.pop("enable_search", None)
        for turn in request.tool_history:
            payload["messages"].append({"role": "assistant", "content": "", "tool_calls": [{
                "id": turn.call.call_id, "type": "function", "function": {
                    "name": turn.call.name, "arguments": json.dumps(turn.call.arguments, ensure_ascii=False),
                },
            }]})
            payload["messages"].append({"role": "tool", "tool_call_id": turn.call.call_id, "content": turn.result})
        if request.response_schema:
            payload["response_format"] = {"type": "json_object"}
            payload["messages"].insert(0, {"role": "system", "content": "Return only a JSON object that matches this schema: "
                                          + json.dumps(request.response_schema.model_json_schema())})
        elif request.tool_options:
            types = {str: "string", int: "integer", float: "number", bool: "boolean"}
            payload["tools"] = [{"type": "function", "function": {
                "name": tool.name, "description": tool.description, "parameters": {
                    "type": "object", "properties": {key: {"type": types[value]} for key, value in tool.fields.items()},
                    "required": list(tool.fields), "additionalProperties": False,
                },
            }} for tool in request.tool_options]
            if isinstance(self, DeepSeekProvider):
                payload["tool_choice"] = "required"
        http_request = Request(self.endpoint, data=json.dumps(payload).encode(),
                               headers={"Authorization": "Bearer " + self._api_key, "Content-Type": "application/json"},
                               method="POST")
        try:
            with build_opener(_NoRedirect).open(http_request, timeout=timeout) as opened:
                raw = opened.read(256 * 1024 + 1)
        except HTTPException as error:
            raise OSError('Model response transport interrupted; no complete reply was accepted') from error
        if len(raw) > 256 * 1024:
            raise ValueError("Model response exceeds size limit")
        data = json.loads(raw)
        choice = data["choices"][0]
        finish_reason = choice.get("finish_reason")
        usage = data.get("usage") or {}
        if finish_reason is not None and finish_reason not in {"stop", "tool_calls"}:
            return ModelReply(data["model"], None, (), usage.get("prompt_tokens"), usage.get("completion_tokens"),
                              finish_reason=finish_reason)
        message = choice["message"]
        calls = tuple(SuggestedTool(entry["function"]["name"], json.loads(entry["function"]["arguments"]), entry.get("id"))
                      for entry in message.get("tool_calls") or ())
        content = json.loads(message["content"]) if request.response_schema and message.get("content") else None
        return ModelReply(data["model"], content, calls, usage.get("prompt_tokens"), usage.get("completion_tokens"),
                          message.get("content") if request.plain_text else None, finish_reason)


class DashScopeProvider(_ChatCompletionsProvider):
    nonthinking_options = {"enable_thinking": False, "enable_search": False}

    def __init__(self, endpoint: str, api_key: str) -> None:
        parts = urlsplit(endpoint)
        allowed = {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}
        host = parts.hostname or ""
        if (
            parts.scheme != "https" or parts.port not in (None, 443)
            or parts.username is not None or parts.query or parts.fragment
            or not parts.path.endswith("/compatible-mode/v1/chat/completions")
            or not (host in allowed or host.endswith(".cn-beijing.maas.aliyuncs.com"))
        ):
            raise ValueError("Unapproved DashScope endpoint format")
        super().__init__(endpoint, api_key)


class DeepSeekProvider(_ChatCompletionsProvider):
    nonthinking_options = {"thinking": {"type": "disabled"}}

    def __init__(self, api_key: str, base_url: str = "https://api.deepseek.com") -> None:
        base_url = base_url.rstrip("/")
        if base_url not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
            raise ValueError("Use the official DeepSeek OpenAI-compatible API base URL")
        super().__init__(base_url + "/chat/completions", api_key)
