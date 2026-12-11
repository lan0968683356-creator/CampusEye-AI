"""CampusEye AI 擁擠預測模組

方法（可解釋、適合說明書）：
1. 把過去 28 天的人數快照整理成「星期幾 × 幾點」的每小時平均
2. 預測某個時段 = 同星期同時段平均（權重 2）＋ 所有日子同時段平均（權重 1）
3. 依照「今天最近一小時」比平常多或少，等比例調整接下來幾小時（越遠影響越小）
4. 用「留一天交叉驗證」算出平均絕對誤差（MAE），代表預測平均差幾人
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta


def hourly_table(conn, days: int = 28) -> dict:
    """回傳 {(日期, 小時): 平均人數}"""
    since = (datetime.now() - timedelta(days=days)).date().isoformat()
    rows = conn.execute("""SELECT substr(ts,1,10) AS day, CAST(substr(ts,12,2) AS INTEGER) AS hour,
                                  AVG(count) AS avg_count
                           FROM samples WHERE ts >= ? GROUP BY day, hour""", (since,)).fetchall()
    return {(r["day"], r["hour"]): float(r["avg_count"]) for r in rows}


def _profile(table: dict, exclude_day: str | None = None):
    by_wd_hour, by_hour = defaultdict(list), defaultdict(list)
    for (day, hour), value in table.items():
        if day == exclude_day:
            continue
        wd = datetime.fromisoformat(day).weekday()
        by_wd_hour[(wd, hour)].append(value)
        by_hour[hour].append(value)
    return by_wd_hour, by_hour


def _predict_slot(by_wd_hour, by_hour, weekday: int, hour: int):
    a = by_wd_hour.get((weekday, hour), [])
    b = by_hour.get(hour, [])
    if not a and not b:
        return None
    total, weight = 0.0, 0
    if a:
        total += 2 * sum(a) / len(a)
        weight += 2
    if b:
        total += sum(b) / len(b)
        weight += 1
    return total / weight


def backtest_mae(table: dict):
    """留一天交叉驗證：每次拿掉一天，用其他天預測那一天，計算平均誤差"""
    days = sorted({d for d, _ in table})
    if len(days) < 3:
        return None, 0
    errors = []
    for day in days:
        by_wd_hour, by_hour = _profile(table, exclude_day=day)
        wd = datetime.fromisoformat(day).weekday()
        for (d, hour), actual in table.items():
            if d != day:
                continue
            pred = _predict_slot(by_wd_hour, by_hour, wd, hour)
            if pred is not None:
                errors.append(abs(pred - actual))
    if not errors:
        return None, 0
    return round(sum(errors) / len(errors), 2), len(errors)


def forecast(conn, threshold: int, horizon: int = 6) -> dict:
    table = hourly_table(conn)
    days = sorted({d for d, _ in table})
    now = datetime.now()
    if len(days) < 2:
        return {"ready": False, "days": len(days),
                "message": "資料不足：至少需要 2 天的監測紀錄才能預測。可以先用「產生 7 天模擬資料」體驗功能。"}

    by_wd_hour, by_hour = _profile(table)
    # 今天最近一小時：實際值 ÷ 平常值，代表今天比平常擠還是空
    today = now.date().isoformat()
    recent = table.get((today, now.hour)) or table.get((today, now.hour - 1))
    base_now = _predict_slot(by_wd_hour, by_hour, now.weekday(), now.hour)
    ratio = 1.0
    if recent is not None and base_now and base_now > 0.3:
        ratio = max(0.5, min(2.0, recent / base_now))

    points = []
    for step in range(1, horizon + 1):
        t = now + timedelta(hours=step)
        base = _predict_slot(by_wd_hour, by_hour, t.weekday(), t.hour)
        if base is None:
            points.append({"hour": f"{t.hour:02d}:00", "value": None, "level": "unknown"})
            continue
        decay = 0.6 ** (step - 1)                    # 越遠的時段，今天的狀況影響越小
        value = max(0.0, base * (1 + (ratio - 1) * decay))
        level = "high" if value >= threshold else ("mid" if value >= threshold * 0.6 else "low")
        points.append({"hour": f"{t.hour:02d}:00", "value": round(value, 1), "level": level})

    known = [p for p in points if p["value"] is not None]
    best = min(known, key=lambda p: p["value"]) if known else None
    busiest = max(known, key=lambda p: p["value"]) if known else None
    mae, n_eval = backtest_mae(table)
    trend = "比平常擁擠" if ratio > 1.15 else ("比平常空" if ratio < 0.85 else "和平常差不多")
    return {
        "ready": True, "days": len(days), "points": points,
        "best": best, "busiest": busiest,
        "today_ratio": round(ratio, 2), "trend": trend,
        "mae": mae, "eval_points": n_eval,
        "message": f"根據 {len(days)} 天的資料預測；今天{trend}。",
    }
