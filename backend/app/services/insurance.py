"""insurance领域服务"""
from __future__ import annotations
from datetime import date
from typing import Any
from app.services import coverage
from app.services.base import BaseModuleService
from app.store import store


class InsuranceService(BaseModuleService):
    MODULE = "insurance"
    ENTITY = "保险单"
    OPERATION_TERM = "确认投保"
    LIST_FIELDS = [
        "保险单号", "承保文物", "保额", "保险期限", "承保地点范围", "承保公司",
        "登记日期", "保险状态", "关联判定单", "当前生效保障", "续保待办", "备注说明",
    ]
    REQUIRED_FIELDS = ["保险单号", "承保文物", "保额"]
    STATUS_ORDER = ["草稿", "待确认", "已投保", "已到期"]
    ACTION_RULES = {"确认投保": "已投保", "续保办理": "待确认", "终止保险": "已到期"}
    NEGATIVE_ACTIONS = []

    def get_insurances_by_relic(self, relic_name: str) -> list[dict[str, Any]]:
        rows = store.rows(self.MODULE)
        return [row for row in rows if coverage.relic_matches(row.get("承保文物"), relic_name)]

    def total_coverage(self) -> dict[str, Any]:
        rows = store.rows(self.MODULE)
        total = len(rows)
        active = sum(1 for row in rows if row.get("status") == "已投保")
        total_amount = sum(float(row.get("保额") or 0) for row in rows)
        return {"total_policies": total, "active": active, "total_coverage": total_amount}

    def check_expiring(self) -> list[dict[str, Any]]:
        rows = store.rows(self.MODULE)
        warning = []
        for row in rows:
            window = coverage.insurance_range(row)
            if row.get("status") == "已投保" and window is not None:
                warning.append({"id": row["id"], "relic": row.get("承保文物"),
                                "period": coverage.range_text(window[0], window[1])})
        return warning

    # -------------------------------------------------- 判定单联动 / 续保待办
    @staticmethod
    def _determination_svc():
        from app.services import service_for
        return service_for("loan_coverage")

    def linked_determination(self, row: dict[str, Any]) -> dict[str, Any] | None:
        svc = self._determination_svc()
        if svc is None:
            return None
        referenced = svc.find_by_number(str(row.get("关联判定单") or ""))
        if referenced is not None:
            return referenced
        linked = svc.linked_determinations(policy_number=str(row.get("保险单号") or ""))
        if linked:
            return linked[0]
        # 未登记关联时，按文物找到仍存在缺口的判定单，作为续保待办来源。
        candidates = [
            entry for entry in svc.linked_determinations(relic=str(row.get("承保文物") or ""))
            if entry.get("status") == "存在缺口"
        ]
        return candidates[0] if len(candidates) == 1 else None

    def renewal_todo(self, row: dict[str, Any]) -> str:
        return str(row.get("续保待办") or "")

    def effective_text(self, row: dict[str, Any]) -> str:
        """保险工作台展示已生效保障，不把待确认/草稿当成覆盖。"""
        return coverage.effective_text(row)

    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        """保险工作台展示已生效保障；待确认/草稿的日子不能算覆盖。"""
        row["当前生效保障"] = coverage.effective_text(row)
        determination = self.linked_determination(row)
        if determination is not None:
            row["关联判定单"] = determination.get("判定编号") or row.get("关联判定单") or ""
            if determination.get("status") == "存在缺口":
                gap = determination.get("缺口日期") or "未注明"
                if str(row.get("保险状态") or "") == "续保待确认":
                    row["续保待办"] = (
                        f"续保办理中：本单待确认，确认投保后覆盖判定单缺口 {gap}")
                else:
                    row["续保待办"] = (
                        f"判定单 {determination.get('判定编号')} 缺口 {gap}，"
                        f"需续保至 {determination.get('保障终期')}")
            else:
                row["续保待办"] = (
                    f"判定单 {determination.get('判定编号')} 整趟保障已核实，本单已计入保障")
        return row

    def list_entries(self, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        items, total = super().list_entries(**kwargs)
        for row in items:
            self._decorate(row)
        return items, total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._decorate(entry) if entry is not None else None

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is None:
            return entry, missing
        # 起止日期、承保地点范围等字段不在旧的登记结构里，这里显式承接。
        for field in ("保险起期", "保险终期", "承保地点范围", "关联判定单", "备注说明"):
            if values.get(field):
                entry[field] = values[field]
        # 引用判定单登记的新保单：按判定单缺口补上起止日期与续保待办。
        determination = self.linked_determination(entry)
        if determination is not None:
            entry["关联判定单"] = determination.get("判定编号") or ""
            if not coverage.insurance_range(entry) and determination.get("缺口日期"):
                gaps = str(determination["缺口日期"]).split("、")
                start, end = date.fromisoformat(gaps[0]), date.fromisoformat(gaps[-1])
                entry["保险起期"] = coverage.iso(start)
                entry["保险终期"] = coverage.iso(end)
                entry["保险期限"] = coverage.range_text(start, end)
            if not entry.get("承保地点范围"):
                entry["承保地点范围"] = determination.get("借展单位") or ""
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["保险状态"] = "续保待确认"
            entry["续保待办"] = (
                f"续保办理中：覆盖判定单 {entry['关联判定单']} 缺口 "
                f"{determination.get('缺口日期') or '未注明'}，确认投保后计入保障")
        if not entry.get("保险期限"):
            window = coverage.insurance_range(entry)
            if window is not None:
                entry["保险期限"] = coverage.range_text(window[0], window[1])
        self._decorate(entry)
        return entry, []

    # ------------------------------------------------------------ 状态流转
    def run_action(self, entry_id: int, action: str) -> tuple:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"

        if action == "确认投保":
            relic_name = entry.get("承保文物", "")
            reg_rows = store.rows("relic_registry")
            if not any(r.get("文物名称") == relic_name and r.get("status") == "已登记"
                       for r in reg_rows):
                return None, f"文物「{relic_name}」尚未完成登记必须是已登记文物才能投保"
            window = coverage.insurance_range(entry)
            if window is None:
                return None, (
                    f"保险单 {entry.get('保险单号')} 缺少有效日期范围，"
                    f"确认前须登记保险起期和保险终期")
            entry["生效日期"] = date.today().isoformat()

        elif action == "续保办理":
            window = coverage.insurance_range(entry)
            determination = self.linked_determination(entry)
            if window is None and determination is not None and determination.get("缺口日期"):
                gaps = str(determination["缺口日期"]).split("、")
                start, end = date.fromisoformat(gaps[0]), date.fromisoformat(gaps[-1])
                entry["保险起期"] = coverage.iso(start)
                entry["保险终期"] = coverage.iso(end)
                entry["保险期限"] = coverage.range_text(start, end)
                if not entry.get("承保地点范围"):
                    entry["承保地点范围"] = determination.get("借展单位") or ""
                entry["关联判定单"] = determination.get("判定编号") or ""
            window = coverage.insurance_range(entry)
            if window is None:
                return None, (
                    f"保险单 {entry.get('保险单号')} 缺少保险起止日期，"
                    f"无法据判定单缺口生成续保待办")
            entry["保险状态"] = "续保待确认"
            entry["续保待办"] = (
                f"续保办理中：{coverage.range_text(window[0], window[1])}，"
                f"确认投保后覆盖判定单缺口")

        elif action == "终止保险":
            entry["生效日期"] = ""
            entry["续保待办"] = "保险已终止，需重新确认保障"

        target = self.ACTION_RULES[action]
        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS

        # 保单状态先落库，再回写判定单与借展待办，避免把刚确认的保单当成未生效。
        sync_note = ""
        if action in ("确认投保", "终止保险"):
            sync_note = self._sync_to_loan(str(entry.get("承保文物") or ""),
                                           str(entry.get("保险单号") or "")
                                           if action == "确认投保" else None)
        self._decorate(entry)
        return entry, f"{self.ENTITY}已{action}{sync_note}"

    def _sync_to_loan(self, relic: str, policy_number: str | None) -> str:
        svc = self._determination_svc()
        if svc is None:
            return ""
        touched = svc.sync_after_policy_change(relic=relic, policy_number=policy_number)
        if not touched["determinations"] and not touched["loans"]:
            return ""
        return (
            f"，已回写判定单 {'、'.join(touched['determinations']) or '无'} 与 "
            f"{len(touched['loans'])} 条借展待办")
