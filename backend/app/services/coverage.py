"""借展保障判定引擎。

把借展期限按天展开，逐日核对「已生效」保单是否同时满足：
1. 承保文物包括本次借展文物；
2. 承保地点范围包括本次借展单位/展馆；
3. 该日的确落在保单有效日期范围内。

只有三项都满足的保单才能用于判定。待确认、草稿、已到期的保单不算已生效保障，
但会在判定结果里单列为「待确认保单」，提醒馆员缺口由哪张接续保单承接。
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from app.store import store

_DATE_PATTERN = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})")
_UNRESTRICTED_SCOPE = {"", "全国", "境内", "不限", "全部", "通用", "无限制"}


# ---------------------------------------------------------------------------
# 日期解析：兼容「2026-11-08」「2026-11-08 至 2026-11-12」「2026/11/08」等写法
# ---------------------------------------------------------------------------
def parse_dates(value: Any) -> list[date]:
    """从一段文本里按出现顺序提取所有日期，无法识别的片段会被忽略。"""
    dates: list[date] = []
    for year, month, day in _DATE_PATTERN.findall(str(value or "")):
        try:
            dates.append(date(int(year), int(month), int(day)))
        except ValueError:
            continue
    return dates


def parse_range(value: Any) -> tuple[date, date] | None:
    dates = parse_dates(value)
    if not dates:
        return None
    return dates[0], dates[-1]


def insurance_range(row: dict[str, Any]) -> tuple[date, date] | None:
    """返回保单有效日期范围（含首尾两日）。

    新保单登记「保险起期/保险终期」；老保单只有「保险期限」一个字段，
    既可能只写一天，也可能写成「起 至 止」区间，这里统一兼容。
    """
    start_dates = parse_dates(row.get("保险起期"))
    end_dates = parse_dates(row.get("保险终期"))
    legacy = parse_range(row.get("保险期限"))

    start = start_dates[0] if start_dates else (legacy[0] if legacy else None)
    end = end_dates[-1] if end_dates else (legacy[1] if legacy else None)
    if start is None and end is not None:
        start = end
    if end is None and start is not None:
        end = start
    if start is None or end is None:
        return None
    if end < start:
        start, end = end, start
    return start, end


def loan_range(row: dict[str, Any]) -> tuple[date, date] | None:
    """借展窗口：起运日（借展期限）到回馆日（归还日期），首尾都计入。"""
    term_dates = parse_dates(row.get("借展期限"))
    return_dates = parse_dates(row.get("归还日期"))

    start = term_dates[0] if term_dates else (return_dates[0] if return_dates else None)
    end = return_dates[-1] if return_dates else (term_dates[-1] if term_dates else None)
    if start is None and end is not None:
        start = end
    if end is None and start is not None:
        end = start
    if start is None or end is None:
        return None
    if end < start:
        start, end = end, start
    return start, end


def day_list(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


# ---------------------------------------------------------------------------
# 匹配规则
# ---------------------------------------------------------------------------
def relic_matches(policy_relic: Any, loan_relic: Any) -> bool:
    a = str(policy_relic or "").strip()
    b = str(loan_relic or "").strip()
    if not a or not b:
        return False
    if a == b:
        return True
    tokens = [part.strip() for part in re.split(r"[、,，;；/|]", a) if part.strip()]
    if b in tokens:
        return True
    return b in a or a in b


def venue_matches(scope: Any, venue: Any) -> bool:
    """承保地点范围是否覆盖本次借展单位。

    老保单没有「承保地点范围」字段，视为未限定地点，保持向后兼容；
    新保单一旦写明范围（例如「省博物馆」），就不再覆盖范围外的借展。
    """
    scope_text = str(scope or "").strip()
    if scope_text in _UNRESTRICTED_SCOPE:
        return True
    venue_text = str(venue or "").strip()
    if not venue_text:
        return False
    return venue_text in scope_text or scope_text in venue_text


def policy_applies(row: dict[str, Any], relic: str, venue: str) -> bool:
    return (
        str(row.get("status")) == "已投保"
        and relic_matches(row.get("承保文物"), relic)
        and venue_matches(row.get("承保地点范围"), venue)
    )


# ---------------------------------------------------------------------------
# 格式化
# ---------------------------------------------------------------------------
def iso(value: date | None) -> str:
    return value.isoformat() if value else ""


def dates_text(dates: list[date]) -> str:
    return "、".join(iso(item) for item in dates)


def range_text(start: date | None, end: date | None) -> str:
    if start is None or end is None:
        return ""
    return iso(start) if start == end else f"{iso(start)} 至 {iso(end)}"


def policy_line(row: dict[str, Any], start: date, end: date) -> str:
    return f"{row.get('保险单号') or '未保单号'}（{range_text(start, end)}，已投保）"


def pending_line(row: dict[str, Any], start: date, end: date) -> str:
    status = row.get("status") or "待确认"
    return f"{row.get('保险单号') or '未保单号'}（{range_text(start, end)}，{status}，未生效）"


def effective_text(row: dict[str, Any]) -> str:
    """保险工作台展示用：只有「已投保」才叫已生效保障。"""
    window = insurance_range(row)
    if str(row.get("status")) == "已投保":
        return range_text(window[0], window[1]) + "（已生效）" if window else "已投保（未登记有效日期）"
    status = row.get("status") or "待确认"
    if window:
        return f"{range_text(window[0], window[1])}（{status}，未生效）"
    return f"{status}，未生效"


def policies_for_loan(loan: dict[str, Any]) -> list[tuple[date, date, dict[str, Any]]]:
    """列出与借展文物、借展窗口有交集的所有保单（含未生效保单）。"""
    relic = str(loan.get("借展文物") or "")
    window = loan_range(loan)
    if window is None:
        return []
    loan_start, loan_end = window
    candidates: list[tuple[date, date, dict[str, Any]]] = []
    for row in store.rows("insurance"):
        if not relic_matches(row.get("承保文物"), relic):
            continue
        policy_window = insurance_range(row)
        if policy_window is None:
            continue
        start, end = policy_window
        if end < loan_start or start > loan_end:
            continue
        candidates.append((start, end, row))
    candidates.sort(key=lambda item: (item[0], item[1], str(item[2].get("保险单号"))))
    return candidates


def continuation_text(loan: dict[str, Any]) -> str:
    """回给借展审批列表：接续保单覆盖了哪几天、是否已经生效。

    第一段保单之后开始的保单视为接续保单；如果承保地点不覆盖本次借展，
    也会标出来，避免馆员误以为它在保障范围内。
    """
    candidates = policies_for_loan(loan)
    if not candidates:
        return "无相关保单"
    primary_start = candidates[0][0]
    continuation = [item for item in candidates if item[0] > primary_start]
    if not continuation:
        return "无接续保单"
    venue = str(loan.get("借展单位") or "")
    parts: list[str] = []
    for start, end, row in continuation:
        if str(row.get("status")) == "已投保" and venue_matches(row.get("承保地点范围"), venue):
            state = "已生效"
        elif str(row.get("status")) == "已投保":
            state = f"承保地点为{row.get('承保地点范围') or '未注明'}，不覆盖本次借展"
        else:
            state = f"{row.get('status') or '待确认'}，未生效"
        parts.append(f"{row.get('保险单号') or '未保单号'}：{range_text(start, end)}（{state}）")
    return "；".join(parts)


# ---------------------------------------------------------------------------
# 主判定
# ---------------------------------------------------------------------------
def evaluate_loan(loan: dict[str, Any]) -> dict[str, Any]:
    """逐日判定借展全程保障，返回缺口、可用保单、待确认保单等完整依据。"""
    relic = str(loan.get("借展文物") or "").strip()
    venue = str(loan.get("借展单位") or "").strip()
    window = loan_range(loan)
    if window is None:
        return {
            "relic": relic,
            "venue": venue,
            "start": "",
            "end": "",
            "day_count": 0,
            "dates": [],
            "covered_dates": [],
            "gap_dates": [],
            "gap_text": "",
            "covered_text": "",
            "usable_policies": [],
            "pending_policies": [],
            "policy_text": "",
            "pending_text": "",
            "continuation_text": continuation_text(loan),
            "status": "待判定",
            "complete": False,
            "message": "借展期限或归还日期不完整，无法按日核对整趟保障",
        }

    start, end = window
    days = day_list(start, end)
    covered: set[date] = set()
    usable: list[dict[str, Any]] = []
    policy_lines: list[str] = []

    for row in store.rows("insurance"):
        if not policy_applies(row, relic, venue):
            continue
        policy_window = insurance_range(row)
        if policy_window is None:
            continue
        policy_start, policy_end = policy_window
        overlap = [day for day in days if policy_start <= day <= policy_end]
        if not overlap:
            continue
        covered.update(overlap)
        policy_lines.append(policy_line(row, policy_start, policy_end))
        usable.append({
            "id": row.get("id"),
            "保险单号": row.get("保险单号"),
            "start": iso(policy_start),
            "end": iso(policy_end),
            "covered_dates": [iso(day) for day in overlap],
            "covered_count": len(overlap),
        })

    gaps = [day for day in days if day not in covered]

    pending: list[dict[str, Any]] = []
    pending_lines: list[str] = []
    for row in store.rows("insurance"):
        if str(row.get("status")) not in ("待确认", "草稿"):
            continue
        if not relic_matches(row.get("承保文物"), relic):
            continue
        if not venue_matches(row.get("承保地点范围"), venue):
            continue
        policy_window = insurance_range(row)
        if policy_window is None:
            continue
        policy_start, policy_end = policy_window
        overlap = [day for day in days if policy_start <= day <= policy_end]
        if not overlap:
            continue
        pending_lines.append(pending_line(row, policy_start, policy_end))
        pending.append({
            "id": row.get("id"),
            "保险单号": row.get("保险单号"),
            "status": row.get("status"),
            "start": iso(policy_start),
            "end": iso(policy_end),
            "covered_dates": [iso(day) for day in overlap],
            "covered_count": len(overlap),
        })

    complete = not gaps
    policy_text = "；".join(policy_lines)
    pending_text = "；".join(pending_lines)

    return {
        "relic": relic,
        "venue": venue,
        "start": iso(start),
        "end": iso(end),
        "day_count": len(days),
        "dates": [iso(day) for day in days],
        "covered_dates": [iso(day) for day in days if day in covered],
        "gap_dates": [iso(day) for day in gaps],
        "gap_text": dates_text(gaps),
        "covered_text": dates_text([day for day in days if day in covered]),
        "usable_policies": usable,
        "pending_policies": pending,
        "policy_text": policy_text,
        "pending_text": pending_text,
        "continuation_text": continuation_text(loan),
        "status": "保障已核实" if complete else "存在缺口",
        "complete": complete,
        "message": (
            f"借展全程（{iso(start)} 至 {iso(end)}）已连续承保"
            if complete
            else f"借展保障仍有缺口：{dates_text(gaps)}"
        ),
    }


def snapshot_text(determination_no: Any, judged_on: str, result: dict[str, Any]) -> str:
    """生成可留存的判定依据快照，放行后不再随保单变化而改写。"""
    return (
        f"判定单 {determination_no or '未编号'}｜{judged_on} 判定｜"
        f"覆盖 {result.get('start') or '未定'} 至 {result.get('end') or '未定'}｜"
        f"可用保单 {result.get('policy_text') or '无'}｜"
        f"已保障 {result.get('covered_text') or '无'}｜"
        f"缺口 {result.get('gap_text') or '无'}｜"
        f"待确认 {result.get('pending_text') or '无'}"
    )
