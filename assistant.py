"""CampusEye AI 生成式 AI 空間助理

資料最小化原則：傳給 AI 的只有「匿名統計數字」，不含任何影像、檔名或個人資料。
使用者可以在畫面上預覽實際送出的內容。
"""
from __future__ import annotations

import json
import time

PROVIDERS = {
    "gemini": {"name": "Google Gemini（有免費額度）", "kind": "gemini", "model": "gemini-3.5-flash",
               "backup": "gemini-3.5-flash-lite", "base_url": "", "need_key": True,
               "help": "到 Google AI Studio（aistudio.google.com）免費申請金鑰"},
    "ollama": {"name": "Ollama（本機離線，資料不出電腦）", "kind": "openai", "model": "qwen3:8b", "backup": "",
               "base_url": "http://localhost:11434/v1", "need_key": False,
               "help": "先安裝 Ollama，並在命令提示字元輸入：ollama pull qwen3:8b"},
    "openai": {"name": "OpenAI", "kind": "openai", "model": "gpt-5-mini", "backup": "",
               "base_url": "", "need_key": True, "help": "模型名稱以官網列表為準"},
    "claude": {"name": "Anthropic Claude", "kind": "claude", "model": "claude-haiku-5-5", "backup": "",
               "base_url": "", "need_key": True, "help": "到 console.anthropic.com 申請金鑰"},
    "custom": {"name": "其他（OpenAI 相容格式）", "kind": "openai", "model": "", "backup": "",
               "base_url": "", "need_key": True, "help": "例如 Groq：https://api.groq.com/openai/v1"},
    "none": {"name": "不使用生成式 AI（離線規則報告）", "kind": "none", "model": "", "backup": "",
             "base_url": "", "need_key": False, "help": "只用統計規則產生簡易報告，不會連網"},
}

SYSTEM_RULES = """你是「CampusEye AI 空間助理」，協助管理人員理解校園空間的人流狀況。
規則：
1. 只能根據提供的匿名統計資料回答，資料裡沒有的內容要明確說「資料中沒有這項資訊」，不可以編造。
2. 人數是「畫面中的估計人數快照」，不是進出人次，也不能用來辨識任何人、判斷逃課或違規。
3. 使用繁體中文，口吻專業、簡潔，重點用條列。
4. 若提到預測，要說明預測有誤差，最後仍需現場人員確認。"""


def ready(cfg: dict) -> bool:
    p = PROVIDERS.get(cfg.get("provider", "none"), PROVIDERS["none"])
    if p["kind"] == "none":
        return False
    return bool(cfg.get("model")) and (bool(cfg.get("api_key")) or not p["need_key"])


def _call_once(cfg: dict, system: str, user: str, model: str) -> str:
    kind = PROVIDERS[cfg["provider"]]["kind"]
    if kind == "gemini":
        from google import genai
        client = genai.Client(api_key=cfg["api_key"], http_options={"timeout": 90000})
        config = {"temperature": 0.4, "system_instruction": system}
        try:
            return client.models.generate_content(
                model=model, contents=user,
                config={**config, "thinking_config": {"thinking_level": "low"}}).text or ""
        except Exception as e:
            if "thinking" in str(e).lower():
                return client.models.generate_content(model=model, contents=user, config=config).text or ""
            raise
    if kind == "claude":
        import anthropic
        client = anthropic.Anthropic(api_key=cfg["api_key"], timeout=90)
        resp = client.messages.create(model=model, max_tokens=2048, temperature=0.4, system=system,
                                      messages=[{"role": "user", "content": user}])
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    from openai import OpenAI
    base = cfg.get("base_url") or None
    client = OpenAI(api_key=cfg.get("api_key") or "ollama", base_url=base,
                    timeout=300 if base and "localhost" in base else 90)
    resp = client.chat.completions.create(model=model, temperature=0.4, messages=[
        {"role": "system", "content": system}, {"role": "user", "content": user}])
    return resp.choices[0].message.content or ""


def friendly_error(msg: str) -> str:
    low = msg.lower()
    if any(w in low for w in ("api key", "api_key", "401", "unauthorized", "authentication", "permission")):
        return "API 金鑰無效，請到「系統設定 → 生成式 AI」重新輸入。"
    if "not found" in low or "404" in low:
        return "找不到這個模型，請確認模型名稱。"
    if "429" in low or "quota" in low or "exhausted" in low:
        return "超過免費額度或每分鐘次數限制，請稍後再試。"
    if "503" in low or "unavailable" in low or "overloaded" in low:
        return "AI 服務目前太忙，請稍後再試。"
    if "connect" in low:
        return "連不到 AI 服務，請確認網路；使用 Ollama 時請確認 Ollama 有在執行。"
    return f"AI 發生錯誤：{msg[:180]}"


def ask(cfg: dict, user: str) -> str:
    fatal = ("api key", "api_key", "401", "403", "404", "not found", "unauthorized", "authentication", "permission")
    for attempt in range(3):
        try:
            return _call_once(cfg, SYSTEM_RULES, user, cfg["model"])
        except Exception as e:
            msg = str(e)
            if any(w in msg.lower() for w in fatal):
                raise RuntimeError(friendly_error(msg)) from e
            if attempt >= 1 and cfg.get("backup") and cfg["backup"] != cfg["model"]:
                try:
                    return _call_once(cfg, SYSTEM_RULES, user, cfg["backup"])
                except Exception as e2:
                    raise RuntimeError(friendly_error(str(e2))) from e2
            if attempt == 2:
                raise RuntimeError(friendly_error(msg)) from e
            time.sleep(4 * (attempt + 1))
    return ""


def chat_prompt(context: dict, question: str, history: list[dict]) -> str:
    convo = "\n".join(f"{'使用者' if h.get('role') == 'user' else '助理'}：{str(h.get('text', ''))[:400]}"
                      for h in history[-6:])
    return (f"【匿名統計資料】\n{json.dumps(context, ensure_ascii=False)}\n\n"
            + (f"【先前對話】\n{convo}\n\n" if convo else "")
            + f"【使用者的問題】\n{question[:500]}")


def report_prompt(context: dict) -> str:
    return (f"【匿名統計資料】\n{json.dumps(context, ensure_ascii=False)}\n\n"
            "請寫一份今日空間使用報告，用 Markdown，包含以下標題，每段 2～4 點，不要開場白：\n"
            "### 今日概況\n### 尖峰時段\n### 接下來的預測\n### 管理建議")


def offline_report(context: dict) -> str:
    today = context.get("today", {})
    fc = context.get("forecast", {})
    hourly = [h for h in today.get("hourly_average", []) if h["people"] is not None]
    lines = ["### 今日概況",
             f"- 今日抽樣 {today.get('samples', 0)} 次，平均畫面人數 {today.get('average', 0)} 人，最高 {today.get('peak', 0)} 人",
             f"- 達到提醒門檻（{context.get('threshold')} 人）共 {today.get('alerts', 0)} 次"]
    lines.append("### 尖峰時段")
    if hourly:
        top = sorted(hourly, key=lambda h: h["people"], reverse=True)[:3]
        lines += [f"- {h['hour']}：平均 {h['people']} 人" for h in top]
    else:
        lines.append("- 今天還沒有監測資料")
    lines.append("### 接下來的預測")
    if fc.get("ready"):
        if fc.get("best"):
            lines.append(f"- 未來 6 小時最不擠：{fc['best']['hour']}（約 {fc['best']['value']} 人）")
        if fc.get("busiest"):
            lines.append(f"- 未來 6 小時最擠：{fc['busiest']['hour']}（約 {fc['busiest']['value']} 人）")
        if fc.get("mae") is not None:
            lines.append(f"- 歷史驗證的平均誤差約 {fc['mae']} 人")
    else:
        lines.append(f"- {fc.get('message', '資料不足，暫時無法預測')}")
    lines += ["### 管理建議", "- 這份是離線規則報告；設定生成式 AI 後可以取得更完整的分析",
              "- 所有數字皆為匿名估計，實際狀況請由現場人員確認"]
    return "\n".join(lines)
