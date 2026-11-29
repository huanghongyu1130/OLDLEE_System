"""OpenAI 相容端點的最小呼叫。參數以「設定」頁為準，頁面沒填的沿用 .env。"""
import json
import re
import time

import httpx
from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.models import AppSetting


class LLMError(Exception):
    pass


def defaults() -> dict:
    """.env 的值與內建預設；max_tokens 為 0 代表不送。"""
    return {"base_url": config.LLM_BASE_URL, "api_key": config.LLM_API_KEY, "model": config.LLM_MODEL,
            "temperature": 0.0, "max_tokens": 0, "timeout": config.LLM_TIMEOUT, "image_max_side": 2000}


def saved() -> dict[str, str]:
    """設定頁存下的值（不含空值）。"""
    with SessionLocal() as db:
        return {s.key: s.value for s in db.scalars(select(AppSetting)) if s.value != ""}


def get_settings() -> dict:
    conf = defaults()
    for k, v in saved().items():
        if k in conf:
            conf[k] = type(conf[k])(v) if not isinstance(conf[k], str) else v
    return conf


def chat(messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False, purpose: str = "") -> dict:
    """回傳 choices[0].message。每次呼叫的成敗與耗時記到 llm_calls（後台監控）。"""
    from app.services import monitor
    s = get_settings()
    if not (s["base_url"] and s["model"]):
        raise LLMError("尚未設定 LLM 端點網址或模型，請到「設定」頁填寫")
    t0 = time.monotonic()
    try:
        msg = _chat(messages, tools, json_mode)
    except LLMError as e:
        monitor.record_llm(purpose, False, int((time.monotonic() - t0) * 1000), str(e))
        raise
    monitor.record_llm(purpose, True, int((time.monotonic() - t0) * 1000))
    return msg


def _chat(messages: list[dict], tools: list[dict] | None, json_mode: bool) -> dict:
    s = get_settings()
    if not (s["base_url"] and s["model"]):
        raise LLMError("尚未設定 LLM 端點網址或模型，請到「設定」頁填寫")
    body: dict = {"model": s["model"], "messages": messages, "temperature": s["temperature"]}
    if s["max_tokens"]:
        body["max_tokens"] = s["max_tokens"]
    if tools:
        body["tools"] = tools
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    url = s["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Authorization": f"Bearer {s['api_key']}"} if s["api_key"] else {}
    try:
        r = httpx.post(url, json=body, headers=headers, timeout=s["timeout"])
        r.raise_for_status()
        return r.json()["choices"][0]["message"]
    except httpx.HTTPStatusError as e:
        if json_mode and e.response.status_code in (400, 422):
            # 有些端點不支援 response_format，改用純文字再解析
            return _chat(messages, tools, json_mode=False)
        raise LLMError(f"LLM 回應錯誤 {e.response.status_code}: {e.response.text[:300]}") from e
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as e:
        raise LLMError(f"LLM 呼叫失敗：{e}") from e


def parse_json(text: str) -> dict:
    """容忍 ```json 圍欄或前後多餘文字。"""
    text = (text or "").strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise LLMError(f"LLM 沒有回傳 JSON：{text[:200]}")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise LLMError(f"LLM 回傳的 JSON 無法解析：{e}") from e


def ask_json(system: str, user_text: str, image_urls: list[str] | None = None, purpose: str = "") -> dict:
    content: list[dict] = [{"type": "text", "text": user_text}]
    for u in image_urls or []:
        content.append({"type": "image_url", "image_url": {"url": u}})
    msg = chat([{"role": "system", "content": system}, {"role": "user", "content": content}], json_mode=True, purpose=purpose)
    return parse_json(msg.get("content") or "")
