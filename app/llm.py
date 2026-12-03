from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

from .config import chat_url


class LLMError(RuntimeError):
    pass


def _post(url: str, key: str, body: dict, timeout: int) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def chat_with_metadata(
    llm_cfg: dict,
    system_prompt: str,
    user_prompt: str,
    emitter=None,
    stage: str | None = None,
) -> tuple[str, str, str | None]:
    """返回正文、思考过程和完成原因。"""
    key = (llm_cfg.get("api_key") or "").strip()
    if not key:
        raise LLMError("未配置 LLM API Key，请在设置中填写")
    base_url = llm_cfg.get("base_url") or "https://api.deepseek.com"
    url = chat_url(base_url)
    model = llm_cfg.get("model") or "deepseek-flash"
    timeout = int(llm_cfg.get("timeout") or 300)
    temperature = float(llm_cfg.get("temperature", 0.4))
    max_tokens = int(llm_cfg.get("max_tokens") or 50000)

    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
        "response_format": {"type": "json_object"},
    }

    thinking = bool(llm_cfg.get("thinking"))
    thinking_param = (llm_cfg.get("thinking_param") or "thinking").strip()
    if thinking_param == "thinking":
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    elif thinking_param == "enable_thinking":
        if thinking:
            body["enable_thinking"] = True
    elif thinking_param == "reasoning_effort":
        if thinking:
            body["reasoning_effort"] = "high"

    last_error: Exception | None = None
    for attempt in range(4):
        try:
            response = _post(url, key, body, timeout)
            choice = response["choices"][0]
            message = choice["message"]
            content = (message.get("content") or "").strip()
            reasoning = (
                message.get("reasoning_content")
                or message.get("reasoning")
                or ""
            ).strip()
            if not content:
                raise LLMError("LLM 返回空内容")
            return content, reasoning, choice.get("finish_reason")
        except urllib.error.HTTPError as exc:
            full_detail = exc.read().decode("utf-8", "replace")
            if emitter is not None:
                emitter.exception(
                    exc, "LLM HTTP 请求失败", stage=stage, level="WARN", detail=full_detail
                )
            detail = full_detail[:800]
            last_error = LLMError(f"LLM HTTP {exc.code}: {detail}")
            if exc.code in (400, 422):
                changed = False
                detail_lower = detail.lower()
                if thinking_param and thinking_param in body and "thinking" in detail_lower:
                    body.pop(thinking_param, None)
                    changed = True
                    if emitter:
                        emitter.log(
                            "WARN",
                            f"接口不接受思考参数 {thinking_param}，已自动关闭该字段",
                            stage=stage,
                        )
                elif "response_format" in body:
                    body.pop("response_format", None)
                    changed = True
                    if emitter:
                        emitter.log(
                            "WARN",
                            "接口不接受 response_format，已改为在文本中提取 JSON",
                            stage=stage,
                        )
                elif thinking_param and thinking_param in body:
                    body.pop(thinking_param, None)
                    changed = True
                    if emitter:
                        emitter.log(
                            "WARN",
                            f"接口不接受思考参数 {thinking_param}，已自动关闭该字段",
                            stage=stage,
                        )
                if changed and attempt < 3:
                    continue
            if exc.code == 429 or exc.code >= 500:
                time.sleep(3 + attempt * 4)
                continue
            raise last_error
        except Exception as exc:  # noqa: BLE001
            if emitter is not None:
                emitter.exception(exc, "LLM 请求失败", stage=stage, level="WARN")
            last_error = exc
            if attempt == 3:
                raise
            time.sleep(2 + attempt * 3)
    raise last_error or LLMError("LLM 请求失败")


def chat(
    llm_cfg: dict,
    system_prompt: str,
    user_prompt: str,
    emitter=None,
    stage: str | None = None,
) -> tuple[str, str]:
    content, reasoning, _ = chat_with_metadata(
        llm_cfg, system_prompt, user_prompt, emitter=emitter, stage=stage
    )
    return content, reasoning


def extract_json(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    if start < 0:
        raise ValueError("未找到 JSON 对象")
    value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    if not isinstance(value, dict):
        raise ValueError("LLM 返回的 JSON 顶层必须是对象")
    return value
