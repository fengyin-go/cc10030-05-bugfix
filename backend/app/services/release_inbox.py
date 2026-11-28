"""港代放行收件栏：按港口收件，只把持有本港有效回执的申报列为可放行。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class ReleaseInboxService(BaseModuleService):
    MODULE = "release_inbox"
    ENTITY = "放行收件"
    OPERATION_TERM = "放入收件栏"
    LIST_FIELDS = [
        "航次编号", "申报港口", "申报单号", "挂靠记录", "回执编号", "确认到港",
        "放行依据", "放行结论", "办理窗口", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "申报港口", "申报单号"]
    STATUS_ORDER = ["可放行", "待补挂靠", "已阻断", "已放行"]
    ACTION_RULES = {}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]):
        # 收件只能通过申报单的「放入放行收件栏」进入，状态由回执与挂靠事实推导
        return None, "放行收件由申报单的「放入放行收件栏」动作产生，不能手工登记"
