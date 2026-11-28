"""港口挂靠领域服务：到港事实（确认/更正）是通关审核与放行的唯一依据。"""
from __future__ import annotations

from typing import Any

from app.services import release
from app.services.base import BaseModuleService
from app.services.cross_module import port_call_in_sequence, voyage_exists
from app.store import store


class PortCallService(BaseModuleService):
    MODULE = "port_call"
    ENTITY = "挂靠记录"
    OPERATION_TERM = "确认挂靠"
    LIST_FIELDS = [
        "航次编号", "挂靠港口", "预计到港", "实际到港", "离港时间", "停留原因", "代理人员",
        "确认到港", "到港事实序号", "到港回执", "到港更正记录", "审核回执", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "挂靠港口", "预计到港"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已离港"]
    ACTION_RULES = {
        "确认挂靠": "已确认",
        "更正到港": "已确认",
        "延长停留": "待确认",
        "申报离港": "已离港",
    }
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 跨模块校验必须在创建条目之前执行，避免自身条目影响顺序判断

        # 跨模块校验：航次必须存在
        voyage_id = values.get("航次编号", "")
        if voyage_id:
            ok, msg = voyage_exists(voyage_id)
            if not ok:
                return None, f"挂靠登记失败：{msg}"

        # 跨模块校验：前一个挂靠必须已离港
        if voyage_id:
            ok, msg = port_call_in_sequence(voyage_id)
            if not ok:
                return None, f"挂靠登记失败：{msg}"

        # 基础必填校验和创建
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        entry["确认到港"] = ""
        entry["到港事实序号"] = 0
        entry["到港回执"] = ""
        entry["到港更正记录"] = ""
        return entry, []

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------
    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        if action == "确认挂靠":
            return self._confirm(entry_id, values)
        if action == "更正到港":
            return self._correct_arrival(entry_id, values)
        result, msg = super().run_action(entry_id, action)
        if result is not None and action == "申报离港":
            release.sync_inboxes_for_port_call(result)
        return result, msg

    def _fact_value(
        self,
        entry: dict[str, Any],
        values: dict[str, Any],
        key: str,
        fallback_field: str,
    ) -> str:
        for name in (key, "实际到港", fallback_field):
            candidate = str(values.get(name, "") or "").strip()
            if candidate:
                return candidate
        return str(entry.get(fallback_field, "") or "").strip()

    def _confirm(self, entry_id: int, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"挂靠记录 {entry_id} 不存在或已归档"
        if entry.get("status") in ("已确认", "已离港"):
            # 重复确认不重复落事实，引导用「更正到港」补报变化
            return None, (
                f"挂靠 #{entry_id} 已于 {entry.get('确认到港', '')} 确认"
                f"（{entry.get('挂靠港口', '')}），如需补报请用「更正到港」"
            )

        arrival = self._fact_value(entry, values, "确认到港", "实际到港")
        if not arrival:
            return None, "确认挂靠失败：缺少实际到港时刻"

        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["确认到港"] = arrival
        entry["实际到港"] = arrival
        entry["到港事实序号"] = release.arrival_fact_version(entry) + 1
        entry["到港回执"] = f"ARR-{entry_id}-{entry['到港事实序号']}"
        release.record_audit(
            "确认挂靠",
            port=str(entry.get("挂靠港口", "")),
            result="通过",
            subject=f"port_call:{entry_id}",
            detail=(
                f"航次 {entry.get('航次编号', '')} 在 {entry.get('挂靠港口', '')} "
                f"确认实际到港 {arrival}（挂靠 #{entry_id}）"
            ),
        )
        release.sync_inboxes_for_port_call(entry)
        return entry, (
            f"挂靠 #{entry_id} 已确认：{entry.get('挂靠港口', '')} 实际到港 {arrival}；"
            f"到港回执 {entry['到港回执']}"
        )

    def _correct_arrival(self, entry_id: int, values: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"挂靠记录 {entry_id} 不存在或已归档"
        if entry.get("status") not in ("已确认", "已离港"):
            return None, f"挂靠 #{entry_id} 尚未确认，不能更正到港事实"

        arrival = self._fact_value(entry, values, "更正到港", "实际到港")
        if not arrival:
            return None, "更正到港失败：缺少补报的实际到港时刻"
        previous = str(entry.get("确认到港", "") or entry.get("实际到港", "")).strip()
        if arrival == previous:
            return self._noop(entry, arrival)

        entry["实际到港"] = arrival
        entry["确认到港"] = arrival
        entry["到港事实序号"] = release.arrival_fact_version(entry) + 1
        entry["到港回执"] = f"ARR-{entry_id}-{entry['到港事实序号']}"
        history = str(entry.get("到港更正记录", "") or "").strip()
        change = f"{previous or '未确认'}→{arrival}"
        entry["到港更正记录"] = f"{history}; {change}" if history else change

        # 旧回执立即失效：收件栏改为等待新到港事实，直到重新审核换发
        superseded = release.supersede_receipts_for_port_call(
            entry, f"挂靠 #{entry_id} 到港事实由 {previous or '未确认'} 更正为 {arrival}")
        release.sync_inboxes_for_port_call(entry)
        release.record_audit(
            "更正到港",
            port=str(entry.get("挂靠港口", "")),
            result="通过",
            subject=f"port_call:{entry_id}",
            detail=(
                f"挂靠 #{entry_id} 到港事实 {previous or '未确认'} 补报为 {arrival}；"
                f"失效回执 {len(superseded)} 份"
            ),
        )
        suffix = (
            f"；{len(superseded)} 份回执转为待换发，放行收件需按新事实重新审核"
            if superseded else ""
        )
        return entry, (
            f"挂靠 #{entry_id} 到港已由 {previous or '未确认'} 更正为 {arrival}；"
            f"到港回执 {entry['到港回执']}{suffix}"
        )

    def _noop(self, entry: dict[str, Any], arrival: str) -> tuple[dict[str, Any] | None, str]:
        """同一到港事实重复更正不产生新版本，也不签发新回执。"""
        return entry, (
            f"挂靠 #{entry.get('id', '')} 到港事实已是 {arrival}，未生成新版本；"
            f"当前到港回执 {entry.get('到港回执', '')}"
        )

    def _decorate(self, row: dict[str, Any]) -> dict[str, Any]:
        row["到港事实"] = row.get("确认到港") or "未确认"
        # 挂靠用回执反查：这条挂靠当前支撑哪几笔放行、对应哪份回执
        row["审核回执"] = "、".join(release.receipt_numbers_for_port_call(row))
        return row

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return self._decorate(entry) if entry is not None else None

    def list_entries(self, **kwargs: Any):
        items, total = super().list_entries(**kwargs)
        for row in items:
            self._decorate(row)
        return items, total
