"""借展保障三场景联调：每个场景独立进程，数据从演示种子重新开始。

用法：python3 -I verify_scenarios.py loan|insurance|venue
  loan       借展入口：判定单生成续保待办 → 保险确认 → 借展放行
  insurance  保险入口：直接确认接续保单 → 回写判定单 → 借展放行
  venue      改用另一展馆专用保单（承保地点不覆盖省博物馆），仍有两日缺口
"""
from __future__ import annotations

import sys

sys.path.insert(0, ".")

from app.services import service_for
from app.store import store

loan_svc = service_for("loan_manage")
ins_svc = service_for("insurance")
cov_svc = service_for("loan_coverage")


def loan_row():
    return next(row for row in store.rows("loan_manage") if row.get("借展文物") == "青釉罐")


def policy(number: str):
    return next(row for row in store.rows("insurance") if row.get("保险单号") == number)


def show_loan(tag: str) -> dict:
    row = loan_svc.get_entry(loan_row()["id"])
    print(f"[{tag}] 借展保障={row['保障状态']} 缺口={row['保障缺口'] or '无'} "
          f"接续={row['接续保单覆盖情况']}")
    return row


def show_determination() -> dict | None:
    dets, _ = cov_svc.list_entries(size=50)
    det = next((item for item in dets if item["借展文物"] == "青釉罐"), None)
    if det:
        print(f"[判定] {det['判定编号']} {det['status']} 缺口={det['缺口日期'] or '无'} "
              f"续保待办={det['续保待办'] or '无'}")
    return det


def try_approve() -> bool:
    entry, message = loan_svc.run_action(loan_row()["id"], "审批借展")
    print(f"[审批] ok={entry is not None} {message}")
    if entry is not None:
        print(f"[放行依据] {entry.get('放行判定依据')}")
    return entry is not None


def scenario_loan() -> None:
    show_loan("初始")
    assert not try_approve(), "存在缺口时不应放行"
    det = show_determination()
    entry, message = cov_svc.run_action(det["id"], "生成续保待办")
    print("[生成续保待办]", message)
    number = entry["续保保单号"]
    todo = policy(number)
    print(f"[续保待办保单] {number} {todo['保险期限']} {todo['status']} "
          f"关联判定单={todo.get('关联判定单')}")
    assert todo["status"] == "待确认" and todo["关联判定单"] == det["判定编号"]
    entry, message = ins_svc.run_action(todo["id"], "确认投保")
    print("[保险确认]", message)
    row = show_loan("确认后")
    assert row["保障状态"] == "保障已核实"
    det = show_determination()
    assert det["status"] == "保障已核实"
    assert try_approve(), "核实后应能放行"
    row = show_loan("放行后")
    assert row["放行判定依据"] and row["放行日期"]


def scenario_insurance() -> None:
    show_loan("初始")
    entry, message = ins_svc.run_action(policy("INSU-0005")["id"], "确认投保")
    print("[保险确认]", message)
    row = show_loan("确认后")
    assert row["保障状态"] == "保障已核实"
    det = show_determination()
    assert det["status"] == "保障已核实"
    entry_policy = ins_svc.get_entry(policy("INSU-0005")["id"])
    print(f"[保险展示] 当前生效保障={entry_policy['当前生效保障']} "
          f"续保待办={entry_policy['续保待办'] or '无'}")
    assert try_approve()


def scenario_venue() -> None:
    show_loan("初始")
    entry, message = ins_svc.run_action(policy("INSU-0006")["id"], "确认投保")
    print("[确认另一展馆保单]", message)
    confirmed = ins_svc.get_entry(policy("INSU-0006")["id"])
    print(f"[保险展示] {confirmed['保险单号']} {confirmed['当前生效保障']}")
    row = show_loan("改用市科技馆保单后")
    assert row["保障状态"] == "存在缺口", "承保地点不覆盖省博物馆的保单不能补缺口"
    assert set(row["保障缺口"].split("、")) == {"2026-11-11", "2026-11-12"}
    assert not try_approve(), "地点不符的保单确认后仍不应放行"
    det = show_determination()
    assert det["status"] == "存在缺口"


def scenario_boundaries() -> None:
    """按日核对的边界：起运日/回馆日都计入，跨格式日期与旧保单兼容。"""
    from datetime import date
    from app.services import coverage
    assert coverage.loan_range({"借展期限": "2026-11-08", "归还日期": "2026-11-12"}) == (
        date(2026, 11, 8), date(2026, 11, 12))
    assert coverage.loan_range({"借展期限": "2026/11/8 至 2026/11/12"}) == (
        date(2026, 11, 8), date(2026, 11, 12))
    assert coverage.loan_range({"借展期限": "2026年11月8日", "归还日期": "2026年11月12日"}) == (
        date(2026, 11, 8), date(2026, 11, 12))
    days = coverage.day_list(date(2026, 11, 8), date(2026, 11, 12))
    assert [d.isoformat() for d in days] == [
        "2026-11-08", "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12"]

    # 旧式保单：只按保险单号 + 一个保险期限日期登记
    legacy = {"status": "已投保", "保险单号": "INSU-LEGACY", "承保文物": "青釉罐",
              "保险期限": "2026-11-11"}
    assert coverage.insurance_range(legacy) == (date(2026, 11, 11), date(2026, 11, 11))
    # 未写承保地点范围视为不限定地点，兼容历史保单
    assert coverage.policy_applies(legacy, "青釉罐", "省博物馆")
    # 写了外地展馆就不覆盖省博物馆
    assert not coverage.policy_applies({**legacy, "承保地点范围": "市科技馆"},
                                       "青釉罐", "省博物馆")

    # 一张覆盖 8—12 的保单即可整趟核实
    insurance_rows = store.rows("insurance")
    insurance_rows.append({
        "id": max((int(r.get("id", 0)) for r in insurance_rows), default=0) + 1,
        "status": "已投保", "pending": False, "abnormal": False,
        "保险单号": "INSU-FULL", "承保文物": "青釉罐", "保额": "1000000",
        "保险期限": "2026-11-08 至 2026-11-12", "保险起期": "2026-11-08",
        "保险终期": "2026-11-12", "承保地点范围": "省博物馆",
    })
    result = coverage.evaluate_loan(loan_row())
    assert result["complete"] and "2026-11-08" in result["covered_text"] \
        and "2026-11-12" in result["covered_text"]
    assert "INSU-FULL" in result["policy_text"]
    print(f"[边界] 已保障={result['covered_text']} 缺口={result['gap_text'] or '无'}")

def scenario_single_gap() -> None:
    """先只留 11 日空缺：12 日已有单独保单覆盖，逐日判定应只报一天。"""
    insurance_rows = store.rows("insurance")
    insurance_rows.append({
        "id": max((int(r.get("id", 0)) for r in insurance_rows), default=0) + 1,
        "status": "已投保", "pending": False, "abnormal": False,
        "保险单号": "INSU-1212", "承保文物": "青釉罐", "保额": "1200000",
        "保险期限": "2026-11-12", "保险起期": "2026-11-12", "保险终期": "2026-11-12",
        "承保地点范围": "省博物馆",
    })
    row = show_loan("只缺 11 日")
    assert row["保障缺口"] == "2026-11-11", row["保障缺口"]
    assert "2026-11-12" in row["已保障日期"]
    det = show_determination()
    assert det["缺口日期"] == "2026-11-11"
    assert not try_approve()
    # 确认覆盖 11—12 日的接续保单后补齐
    entry, message = ins_svc.run_action(policy("INSU-0005")["id"], "确认投保")
    print("[保险确认]", message)
    row = show_loan("确认 11—12 后")
    assert row["保障状态"] == "保障已核实"
    assert try_approve()


SCENARIOS = {
    "loan": scenario_loan,
    "insurance": scenario_insurance,
    "venue": scenario_venue,
    "boundaries": scenario_boundaries,
    "single_gap": scenario_single_gap,
}

if __name__ == "__main__":
    scenario = sys.argv[1] if len(sys.argv) > 1 else "loan"
    SCENARIOS[scenario]()
    print(f"场景 {scenario} 通过")
