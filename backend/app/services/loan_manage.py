"""loan_manage领域服务"""
from __future__ import annotations
from datetime import date
from typing import Any
from app.services import coverage
from app.services.base import BaseModuleService
from app.store import store

class LoanManageService(BaseModuleService):
    MODULE = "loan_manage"
    ENTITY = "借展单"
    OPERATION_TERM = "审批借展"
    LIST_FIELDS = ["借展单位", "借展文物", "借展期限", "归还日期", "审批人员", "展后状态", "借展状态", "备注说明", "保障起期", "保障终期", "保障判定单号", "保障状态", "已保障日期", "保障缺口", "接续保单覆盖情况", "待确认保单", "放行日期", "放行判定依据"]
    REQUIRED_FIELDS = ["借展单位", "借展文物", "借展期限"]
    STATUS_ORDER = ["草稿", "待审批", "借出中", "已归还"]
    ACTION_RULES = {"审批借展": "借出中", "延期处理": "待审批", "确认归还": "已归还"}
    NEGATIVE_ACTIONS = []

    @staticmethod
    def _coverage_svc():
        from app.services import service_for
        return service_for("loan_coverage")

    def overdue_loans(self) -> list[dict[str,Any]]:
        rows = store.rows(self.MODULE)
        overdue = []
        for row in rows:
            if row.get("status")=="借出中":
                overdue.append({"id":row["id"],"relic":row.get("借展文物"),"return_date":row.get("归还日期","")})
        return overdue

    def unit_summary(self) -> dict[str,int]:
        rows = store.rows(self.MODULE)
        s: dict[str,int] = {}
        for row in rows:
            u = row.get("借展单位","未知"); s[u]=s.get(u,0)+1
        return dict(sorted(s.items(),key=lambda kv:-kv[1]))

    def check_insurance_active(self, relic_name:str) -> bool:
        """保留旧接口语义：是否有已生效保单，但不代表整趟借展已连续承保。"""
        ins_rows = store.rows("insurance")
        return any(coverage.policy_applies(row, relic_name, "")
                   for row in ins_rows)

    # ------------------------------------------------------- 保障联动 / 审批
    def coverage_for(self, entry: dict[str, Any]) -> dict[str, Any]:
        """列表展示只做实时判定，不替所有借展单自动建判定单。"""
        return coverage.evaluate_loan(entry)

    def release_record(self, entry: dict[str, Any], determination: dict[str, Any] | None,
                       result: dict[str, Any]) -> None:
        """审批放行时固化当次判定依据，之后保单再变也不改写这条结论。"""
        entry["放行日期"] = determination.get("判定日期") if determination else date.today().isoformat()
        entry["放行判定依据"] = (determination.get("判定依据") if determination
                             else coverage.snapshot_text("-", "", result))
        entry["保障起期"] = result["start"]
        entry["保障终期"] = result["end"]
        entry["已保障日期"] = result["covered_text"]
        entry["保障缺口"] = ""
        entry["接续保单覆盖情况"] = result["continuation_text"]
        entry["待确认保单"] = result["pending_text"]
        svc = self._coverage_svc()
        if svc is not None:
            svc.mark_released(entry, determination)

    def _decorate(self, entry: dict[str, Any]) -> dict[str, Any]:
        if str(entry.get("status")) in ("借出中", "已归还"):
            # 已放行借展只展示当次判定依据，不再用实时保单改写。
            return entry
        result = self.coverage_for(entry)
        entry["保障起期"] = result["start"]
        entry["保障终期"] = result["end"]
        entry["保障状态"] = result["status"]
        entry["已保障日期"] = result["covered_text"]
        entry["保障缺口"] = result["gap_text"]
        entry["接续保单覆盖情况"] = result["continuation_text"]
        entry["待确认保单"] = result["pending_text"]
        svc = self._coverage_svc()
        determination = svc.find_for_loan(int(entry.get("id", 0))) if svc else None
        if determination is not None:
            entry["保障判定单号"] = determination.get("判定编号")
        return entry

    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        items, total = super().list_entries(**kwargs)
        for row in items:
            self._decorate(row)
        return items, total

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in ("借展单位", "借展文物", "借展期限", "归还日期")
            if not str(values.get(field) or "").strip()
        ]
        if not missing:
            start, _ = coverage.parse_range(values.get("借展期限")) or (None, None)
            back = coverage.parse_range(values.get("归还日期"))
            if start is None or back is None:
                missing.append("借展期限与归还日期（需含有效日期）")
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
            "status": self.STATUS_ORDER[0], "pending": True, "abnormal": False,
        }
        for field in ("借展单位", "借展文物", "借展期限", "归还日期", "审批人员",
                      "展后状态", "借展状态", "备注说明"):
            entry[field] = values.get(field)
        rows.append(entry)
        return entry, []

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._decorate(entry) if entry is not None else None

    def run_action(self, entry_id:int, action:str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None: return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES: return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action in ("审批借展", "确认归还") and str(entry.get("status")) in ("借出中", "已归还") \
                and action == "审批借展":
            return None, f"借展单已{entry.get('status')}，不能重复审批或改写当次判定依据"
        if action == "审批借展":
            relic = entry.get("借展文物","")
            window = coverage.loan_range(entry)
            if window is None:
                return None, "借展期限与归还日期不完整，无法核对整趟保障，不能发出放行凭据"
            svc = self._coverage_svc()
            determination = None
            if svc is not None:
                determination, result = svc.ensure_for_loan(entry)
            else:
                result = coverage.evaluate_loan(entry)
            self._decorate(entry)
            if not result["complete"]:
                hint = ""
                if result["pending_text"]:
                    hint = f"；待确认保单 {result['pending_text']} 确认后再审批"
                return None, (
                    f"借展「{relic}」保障未覆盖全程（{result['start']} 至 {result['end']}），"
                    f"缺口 {result['gap_text']}，不能发出借展放行凭据{hint}"
                )
            self.release_record(entry, determination, result)
            entry["保障状态"] = "保障已核实"

        target = self.ACTION_RULES.get(action)
        entry["status"]=target; entry["pending"]=target!=self.STATUS_ORDER[-1]
        entry["abnormal"]=action in self.NEGATIVE_ACTIONS

        if action == "确认归还":
            entry["保障状态"] = "借展已归还"
        elif action == "延期处理":
            entry["放行日期"] = ""
            entry["放行判定依据"] = ""
            entry["保障状态"] = "待重新判定"
            svc = self._coverage_svc()
            if svc is not None:
                svc.reopen_for_loan(entry)
        message = f"{self.ENTITY}已{action}"
        if action == "审批借展":
            message = f"{message}，已按判定单 {entry.get('保障判定单号') or '当日判定'} 核对全程保障"
        return entry, message
