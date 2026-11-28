"""港口审核回执：港口代理据以在本港办理放行的凭据台账。"""
from __future__ import annotations

from typing import Any

from app.services import release
from app.services.base import BaseModuleService


class PortReceiptService(BaseModuleService):
    MODULE = "port_receipt"
    ENTITY = "港口审核回执"
    OPERATION_TERM = "签发回执"
    LIST_FIELDS = [
        "回执编号", "航次编号", "申报港口", "申报单号", "挂靠记录", "确认到港",
        "实际到港", "挂靠事实序号", "办理结果", "放行记录", "签发时间", "办理人员", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "申报港口", "申报单号"]
    STATUS_ORDER = ["有效", "待换发", "已作废"]
    ACTION_RULES = {"作废回执": "已作废"}
    NEGATIVE_ACTIONS = ["作废回执"]

    def create_entry(self, values: dict[str, Any]):
        # 回执只能由审核链路签发，避免手工伪造放行凭据
        return None, "港口审核回执由「审核申报」在核对本港确认挂靠后自动签发，不能手工登记"

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry, msg = super().run_action(entry_id, action, values)
        if entry is not None and action == "作废回执":
            # 作废后收件栏必须同步为不可放行
            release.sync_inbox_for_clearance(entry.get("申报单号", ""))
        return entry, msg
