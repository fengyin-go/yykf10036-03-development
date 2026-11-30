"""借展保障判定单领域服务。

判定单把「借展起运日—回馆日」逐日展开，引用保险登记里已生效的有效保单，
给出哪几天仍有保障缺口。保险登记可以引用判定单生成续保待办；保单确认后
再回写判定单和借展待办。借展审批只有整趟保障已核实才放行，并在借展单上
留下当次判定依据。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.services import coverage
from app.store import store

GAP_STATUS = "存在缺口"
VERIFIED_STATUS = "保障已核实"


def _loan_number(row: dict[str, Any]) -> int | None:
    raw = str(row.get("借展单号") or "").strip()
    if not raw:
        return None
    digits = "".join(ch for ch in raw if ch.isdigit())
    return int(digits) if digits else None


def _pseudo_loan(row: dict[str, Any]) -> dict[str, Any]:
    """把判定单上的起止日期当作借展窗口，复用同一套逐日判定。"""
    return {
        "借展单号": row.get("借展单号"),
        "借展文物": row.get("借展文物"),
        "借展单位": row.get("借展单位"),
        "借展期限": row.get("保障起期"),
        "归还日期": row.get("保障终期"),
    }


class LoanCoverageService(BaseModuleService):
    MODULE = "loan_coverage"
    ENTITY = "借展保障判定单"
    OPERATION_TERM = "确认保障"
    LIST_FIELDS = [
        "判定编号", "借展单号", "借展文物", "借展单位", "保障起期", "保障终期",
        "有效保单号", "已保障日期", "缺口日期", "待确认保单", "接续保单覆盖情况",
        "判定日期", "判定依据", "续保待办",
    ]
    # 可以从借展单号自动带出文物、单位和起止日期，因此不强制录入字段。
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["草稿", "待判定", GAP_STATUS, VERIFIED_STATUS]
    ACTION_RULES = {"重新判定": "待判定", "生成续保待办": GAP_STATUS, "确认保障": VERIFIED_STATUS}
    NEGATIVE_ACTIONS = []

    # ------------------------------------------------------------------ 查询
    def find_for_loan(self, loan_number: int) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if _loan_number(row) == int(loan_number):
                return row
        return None

    def find_by_number(self, number: str) -> dict[str, Any] | None:
        return next((row for row in store.rows(self.MODULE)
                     if str(row.get("判定编号") or "") == str(number or "")), None)

    def refresh_unreleased(self) -> None:
        """列表打开时按当前保单重新逐日判定；已放行的判定保留当次依据。"""
        for entry in store.rows(self.MODULE):
            if entry.get("放行日期"):
                continue
            self.refresh(entry)

    def linked_determinations(self, policy_number: str | None = None,
                              relic: str | None = None) -> list[dict[str, Any]]:
        rows = store.rows(self.MODULE)
        if relic is not None:
            rows = [row for row in rows if coverage.relic_matches(row.get("借展文物"), relic)]
        if policy_number:
            rows = [row for row in rows if policy_number in str(row.get("有效保单号") or "")]
        return list(rows)

    # ------------------------------------------------------------ 判定与回写
    def refresh(self, entry: dict[str, Any], judged_on: str | None = None) -> dict[str, Any]:
        """按当前保单重新逐日判定，并把结果写回判定单字段。"""
        result = coverage.evaluate_loan(_pseudo_loan(entry))
        entry["保障起期"] = result["start"] or entry.get("保障起期") or ""
        entry["保障终期"] = result["end"] or entry.get("保障终期") or ""
        entry["有效保单号"] = "；".join(
            str(item.get("保险单号") or "") for item in result["usable_policies"])
        entry["已保障日期"] = result["covered_text"]
        entry["缺口日期"] = result["gap_text"]
        entry["待确认保单"] = result["pending_text"]
        entry["接续保单覆盖情况"] = result["continuation_text"]
        entry["判定日期"] = judged_on or entry.get("判定日期") or date.today().isoformat()
        entry["判定依据"] = coverage.snapshot_text(
            entry.get("判定编号"), entry["判定日期"], result)
        if result["day_count"] == 0:
            entry["status"] = "待判定"
            entry["pending"] = True
            entry["abnormal"] = False
        elif result["complete"]:
            entry["status"] = VERIFIED_STATUS
            entry["pending"] = False
            entry["abnormal"] = False
        else:
            entry["status"] = GAP_STATUS
            entry["pending"] = True
            entry["abnormal"] = True
        if result["gap_dates"]:
            linked = self._linked_renewal_policy(entry)
            if linked is not None and str(linked.get("status")) != "已投保":
                entry["续保保单号"] = linked.get("保险单号")
                entry["续保待办"] = (
                    f"续保保单 {linked.get('保险单号')}（{linked.get('status')}）待确认，"
                    f"确认投保后覆盖 {entry['缺口日期']}")
            else:
                entry["续保待办"] = (
                    f"需为「{result['relic'] or '借展文物'}」续保 {result['gap_text']}，"
                    f"承保地点须包括「{result['venue'] or '借展单位'}」")
        elif entry.get("续保保单号"):
            entry["续保待办"] = f"续保保单 {entry['续保保单号']} 已确认生效，整趟保障已补齐"
        return result

    def ensure_for_loan(self, loan: dict[str, Any], judged_on: str | None = None,
                        create: bool = True) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        """为借展单取到一份当次判定单；缺失时按需生成，并同步借展窗口。"""
        entry = self.find_for_loan(int(loan.get("id", 0)))
        if entry is None and create:
            entry = self._create_for_loan(loan)
        if entry is None:
            return None, coverage.evaluate_loan(loan)
        window = coverage.loan_range(loan)
        if window is not None:
            entry["保障起期"] = coverage.iso(window[0])
            entry["保障终期"] = coverage.iso(window[1])
        self.refresh(entry, judged_on)
        return entry, coverage.evaluate_loan(loan)

    def _create_for_loan(self, loan: dict[str, Any]) -> dict[str, Any]:
        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": "草稿",
            "pending": True,
            "abnormal": False,
        }
        entry.update({field: "" for field in self.LIST_FIELDS})
        entry["判定编号"] = self._next_number(rows)
        entry["借展单号"] = str(loan.get("id", ""))
        entry["借展文物"] = loan.get("借展文物", "")
        entry["借展单位"] = loan.get("借展单位", "")
        window = coverage.loan_range(loan)
        if window is not None:
            entry["保障起期"] = coverage.iso(window[0])
            entry["保障终期"] = coverage.iso(window[1])
        rows.append(entry)
        self.refresh(entry)
        return entry

    def _linked_renewal_policy(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        number = str(entry.get("续保保单号") or "").strip()
        if not number:
            return None
        return next((row for row in store.rows("insurance")
                     if str(row.get("保险单号") or "") == number), None)

    def _next_number(self, rows: list[dict[str, Any]]) -> str:
        numbers = [
            int("".join(ch for ch in str(row.get("判定编号") or "") if ch.isdigit()) or 0)
            for row in rows
        ]
        return f"LOAN-COV-{max(numbers, default=0) + 1:04d}"

    # ------------------------------------------------------------ 借展联动
    def sync_loan_fields(self, loan: dict[str, Any]) -> dict[str, Any]:
        """把实时保障结果写回借展单，供审批列表直接展示。

        已经放行的借展保留当次判定依据，不再随保单变化改写保障结论。
        """
        if str(loan.get("status")) in ("借出中", "已归还"):
            return loan
        result = coverage.evaluate_loan(loan)
        entry, _ = self.ensure_for_loan(loan)
        loan["保障起期"] = result["start"]
        loan["保障终期"] = result["end"]
        loan["保障状态"] = result["status"]
        loan["保障缺口"] = result["gap_text"]
        loan["接续保单覆盖情况"] = result["continuation_text"]
        loan["待确认保单"] = result["pending_text"]
        if entry is not None:
            loan["保障判定单号"] = entry.get("判定编号")
        return loan

    def sync_after_policy_change(self, relic: str | None = None,
                                 policy_number: str | None = None) -> dict[str, Any]:
        """保单确认/续保后，回写判定单和尚未放行的借展待办。"""
        touched_determinations: list[str] = []
        touched_loans: list[int] = []
        for entry in store.rows(self.MODULE):
            if entry.get("放行日期"):
                continue
            if relic is not None and not coverage.relic_matches(entry.get("借展文物"), relic):
                continue
            if policy_number and policy_number not in str(entry.get("有效保单号") or "") \
                    and str(entry.get("status")) not in (GAP_STATUS, "待判定"):
                continue
            self.refresh(entry)
            touched_determinations.append(str(entry.get("判定编号") or entry.get("id")))

        for loan in store.rows("loan_manage"):
            if str(loan.get("status")) in ("借出中", "已归还"):
                continue
            if relic is not None and not coverage.relic_matches(loan.get("借展文物"), relic):
                continue
            self.sync_loan_fields(loan)
            determination = self.find_for_loan(int(loan.get("id", 0)))
            if determination is not None and str(determination.get("判定编号")) \
                    not in touched_determinations:
                touched_determinations.append(str(determination.get("判定编号")))
            touched_loans.append(int(loan.get("id", 0)))
        return {"determinations": touched_determinations, "loans": touched_loans}

    # ------------------------------------------------------------- 续保待办
    def reopen_for_loan(self, loan: dict[str, Any]) -> dict[str, Any] | None:
        """借展延期后解除判定单的放行锁定，回到待重新判定。"""
        entry = self.find_for_loan(int(loan.get("id", 0)))
        if entry is None:
            return None
        entry.pop("放行日期", None)
        entry.pop("放行判定依据", None)
        # 延期后借展窗口按借展单重新判定，不再沿用旧的保障起止日期。
        entry["保障起期"] = ""
        entry["保障终期"] = ""
        window = coverage.loan_range(loan)
        if window is not None:
            entry["保障起期"] = coverage.iso(window[0])
            entry["保障终期"] = coverage.iso(window[1])
        self.refresh(entry)
        return entry

    def mark_released(self, loan: dict[str, Any], entry: dict[str, Any] | None) -> None:
        """放行后锁定判定单依据，避免保险后续变化改写借展的历史结论。"""
        if entry is None:
            return
        entry["放行日期"] = loan.get("放行日期") or date.today().isoformat()
        entry["放行判定依据"] = loan.get("放行判定依据") or entry.get("判定依据") or ""

    def create_renewal_todos(self, entry: dict[str, Any]) -> str:
        """按判定单的缺口在保险登记生成续保待办（草稿保单）。"""
        result = coverage.evaluate_loan(_pseudo_loan(entry))
        gap_dates = result.get("gap_dates") or []
        if not gap_dates:
            return ""
        relic = str(entry.get("借展文物") or "")
        venue = str(entry.get("借展单位") or "")
        start = date.fromisoformat(gap_dates[0])
        end = date.fromisoformat(gap_dates[-1])
        marker = f"判定单 {entry.get('判定编号') or ''}"
        renewal_number = str(entry.get("续保保单号") or "")
        existing = self._find_overlapping_policy(relic, venue, start, end, marker, renewal_number)
        if existing is not None:
            existing["关联判定单"] = entry.get("判定编号") or ""
            entry["续保保单号"] = existing.get("保险单号")
            entry["续保待办"] = (
                f"已关联续保保单 {existing.get('保险单号')}（{existing.get('status')}），"
                f"确认投保后覆盖 {entry.get('缺口日期')}")
            return str(existing.get("保险单号"))

        insurance_rows = store.rows("insurance")
        next_number = max(
            (int("".join(ch for ch in str(row.get("保险单号") or "") if ch.isdigit()) or 0)
             for row in insurance_rows),
            default=0,
        ) + 1
        policy = {
            "id": max((int(row.get("id", 0)) for row in insurance_rows), default=0) + 1,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "保险单号": f"INSU-RENEW-{next_number:04d}",
            "承保文物": relic,
            "保额": "",
            "保险期限": coverage.range_text(start, end),
            "保险起期": coverage.iso(start),
            "保险终期": coverage.iso(end),
            "承保地点范围": venue,
            "承保公司": "",
            "登记日期": date.today().isoformat(),
            "保险状态": "续保待确认",
            "生效日期": "",
            "备注说明": f"{marker} 缺口续保，覆盖 {entry.get('缺口日期')}，承保地点 {venue}",
            "关联判定单": entry.get("判定编号") or "",
        }
        insurance_rows.append(policy)
        entry["续保保单号"] = policy["保险单号"]
        entry["续保待办"] = (
            f"已在保险登记生成续保待办 {policy['保险单号']}，"
            f"创建 {policy['保险期限']} 覆盖 {entry.get('缺口日期')}")
        return str(policy["保险单号"])

    @staticmethod
    def _find_overlapping_policy(relic: str, venue: str, start: date, end: date,
                                 marker: str, renewal_number: str = "") -> dict[str, Any] | None:
        """找已经为这份判定单生成、且尚未确认生效的续保保单，避免重复建单。"""
        matches = []
        for row in store.rows("insurance"):
            if str(row.get("status")) not in ("草稿", "待确认"):
                continue
            if not coverage.relic_matches(row.get("承保文物"), relic):
                continue
            if not coverage.venue_matches(row.get("承保地点范围"), venue):
                continue
            window = coverage.insurance_range(row)
            if window is None or window[1] < start or window[0] > end:
                continue
            same_renewal = renewal_number and str(row.get("保险单号") or "") == renewal_number
            same_marker = marker in str(row.get("备注说明") or "")
            if same_renewal or same_marker:
                matches.append(row)
        return min(matches, key=lambda row: str(row.get("保险单号")), default=None)

    # ------------------------------------------------------------ 通用接口
    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        loan_number = _loan_number(values)
        loan = store.find("loan_manage", loan_number) if loan_number is not None else None
        relic = (loan or {}).get("借展文物") or values.get("借展文物")
        venue = (loan or {}).get("借展单位") or values.get("借展单位")
        window = coverage.loan_range(loan) if loan else None
        start_text = values.get("保障起期") or (coverage.iso(window[0]) if window else "")
        end_text = values.get("保障终期") or (coverage.iso(window[1]) if window else "")
        if not str(relic or "").strip() or not str(start_text or "").strip() \
                or not str(end_text or "").strip():
            return None, ["借展单号（或借展文物与保障起止日期）"]

        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": "草稿", "pending": True, "abnormal": False,
        }
        entry.update({field: "" for field in self.LIST_FIELDS})
        entry["判定编号"] = str(values.get("判定编号") or "") or self._next_number(rows)
        entry["借展单号"] = (str(loan_number) if loan_number is not None
                         else str(values.get("借展单号") or ""))
        entry["借展文物"] = str(relic)
        entry["借展单位"] = str(venue or "")
        entry["保障起期"] = str(start_text)
        entry["保障终期"] = str(end_text)
        rows.append(entry)
        self.refresh(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        result = self.refresh(entry)

        if action == "重新判定":
            return entry, result["message"]

        if action == "生成续保待办":
            if not result["gap_dates"]:
                return entry, "整趟借展已连续承保，无需续保待办"
            policy_number = self.create_renewal_todos(entry)
            return entry, f"已按判定单缺口生成续保待办：{policy_number}"

        if action == "确认保障":
            if not result["complete"]:
                return None, (
                    f"整趟保障尚未核实，缺口为 {result['gap_text'] or '无日期可判定'}，"
                    f"不能确认保障或发出借展放行凭据")
            return entry, "整趟借展保障已核实"

        target = self.ACTION_RULES[action]
        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"

    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        self.refresh_unreleased()
        return super().list_entries(**kwargs)

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        if entry is not None and not entry.get("放行日期"):
            self.refresh(entry)
        return entry

    def domain_snapshot(self) -> dict[str, Any]:
        snapshot = super().domain_snapshot()
        snapshot["gap_count"] = sum(
            1 for row in store.rows(self.MODULE) if row.get("status") == GAP_STATUS)
        return snapshot
