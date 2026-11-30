"""借展保障演示场景：市博青釉罐 11 月 8 日起运、12 日回馆。

把这个场景单独放在这里，不动基础示例数据：
- 借展单 4「青釉罐」借往省博物馆，8 日起运、12 日回馆；
- 保单 INSU-0004 已投保，覆盖 11-05 至 11-10，承保地点省博物馆；
- 保单 INSU-0005 待确认，接续覆盖 11-11 至 11-12，承保地点省博物馆；
- 保单 INSU-0006 待确认，覆盖 11-11 至 11-12，但承保地点是市科技馆，
  用来验证「换了另一个展馆专用保单后仍有两日缺口」。
"""
from __future__ import annotations

from typing import Any

DEMO_RELIC = "青釉罐"
DEMO_VENUE = "省博物馆"
DEMO_START = "2026-11-08"
DEMO_END = "2026-11-12"


def _append_once(rows: list[dict[str, Any]], marker_field: str, marker_value: str,
                 row: dict[str, Any]) -> dict[str, Any]:
    existing = next((item for item in rows if item.get(marker_field) == marker_value), None)
    if existing is not None:
        return existing
    row = {"id": max((int(item.get("id", 0)) for item in rows), default=0) + 1, **row}
    rows.append(row)
    return row


def apply_demo_scenario(tables: dict[str, list[dict[str, Any]]]) -> None:
    relic_rows = tables.setdefault("relic_registry", [])
    if not any(row.get("文物名称") == DEMO_RELIC for row in relic_rows):
        _append_once(relic_rows, "文物名称", DEMO_RELIC, {
            "status": "已登记",
            "pending": False,
            "abnormal": False,
            "文物名称": DEMO_RELIC,
            "年代": "南宋",
            "材质": "青釉瓷",
            "出土地点": "市博旧藏",
            "收藏单位": "市博物馆",
            "文物级别": "二级",
            "登记日期": "2026-10-20",
            "备注说明": "市博借展青釉罐，2026-11-08 起运",
        })

    insurance_rows = tables.setdefault("insurance", [])
    _append_once(insurance_rows, "保险单号", "INSU-0004", {
        "status": "已投保",
        "pending": False,
        "abnormal": False,
        "保险单号": "INSU-0004",
        "承保文物": DEMO_RELIC,
        "保额": "1200000",
        "保险期限": "2026-11-05 至 2026-11-10",
        "保险起期": "2026-11-05",
        "保险终期": "2026-11-10",
        "承保地点范围": DEMO_VENUE,
        "承保公司": "人保财险市分公司",
        "登记日期": "2026-10-26",
        "保险状态": "已投保",
        "生效日期": "2026-10-26",
        "备注说明": "青釉罐借展基础保单，保障至 11-10",
    })
    _append_once(insurance_rows, "保险单号", "INSU-0005", {
        "status": "待确认",
        "pending": True,
        "abnormal": False,
        "保险单号": "INSU-0005",
        "承保文物": DEMO_RELIC,
        "保额": "1200000",
        "保险期限": "2026-11-11 至 2026-11-12",
        "保险起期": "2026-11-11",
        "保险终期": "2026-11-12",
        "承保地点范围": DEMO_VENUE,
        "承保公司": "人保财险市分公司",
        "登记日期": "2026-11-06",
        "保险状态": "续保待确认",
        "生效日期": "",
        "备注说明": "接续保单，覆盖 11-11 至 11-12，临近出借仍在确认",
    })
    _append_once(insurance_rows, "保险单号", "INSU-0006", {
        "status": "待确认",
        "pending": True,
        "abnormal": False,
        "保险单号": "INSU-0006",
        "承保文物": DEMO_RELIC,
        "保额": "1200000",
        "保险期限": "2026-11-11 至 2026-11-12",
        "保险起期": "2026-11-11",
        "保险终期": "2026-11-12",
        "承保地点范围": "市科技馆",
        "承保公司": "人保财险市分公司",
        "登记日期": "2026-11-06",
        "保险状态": "展馆专用保单待确认",
        "生效日期": "",
        "备注说明": "市科技馆专场保单，承保地点不覆盖省博物馆",
    })

    loan_rows = tables.setdefault("loan_manage", [])
    loan = _append_once(loan_rows, "借展文物", DEMO_RELIC, {
        "status": "待审批",
        "pending": True,
        "abnormal": False,
        "借展单位": DEMO_VENUE,
        "借展文物": DEMO_RELIC,
        "借展期限": DEMO_START,
        "归还日期": DEMO_END,
        "审批人员": "李馆员",
        "展后状态": "待起运",
        "借展状态": "待审批",
        "备注说明": "市博借出，8 日起运、12 日回馆；接续保单 11-11 起待确认",
    })

    # 判定单先占位，首次查询时会按当时的保单逐日判定并写回结果。
    coverage_rows = tables.setdefault("loan_coverage", [])
    _append_once(coverage_rows, "借展单号", str(loan["id"]), {
        "status": "草稿",
        "pending": True,
        "abnormal": False,
        "判定编号": "LOAN-COV-0001",
        "借展单号": str(loan["id"]),
        "借展文物": DEMO_RELIC,
        "借展单位": DEMO_VENUE,
        "保障起期": DEMO_START,
        "保障终期": DEMO_END,
        "有效保单号": "",
        "已保障日期": "",
        "缺口日期": "",
        "待确认保单": "",
        "接续保单覆盖情况": "",
        "判定日期": "",
        "判定依据": "",
        "续保待办": "",
    })
