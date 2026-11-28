"""放行审计：审核、确认挂靠、更正到港、办理放行的接受与拒绝记录。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class ReleaseAuditService(BaseModuleService):
    MODULE = "release_audit"
    ENTITY = "办理记录"
    OPERATION_TERM = "记录办理"
    LIST_FIELDS = [
        "动作", "航次编号", "申报港口", "申报单号", "办理对象", "办理结果", "说明", "发生时间",
    ]
    REQUIRED_FIELDS = ["动作", "办理结果"]
    STATUS_ORDER = ["成功", "拒绝", "已归档"]
    ACTION_RULES = {"归档记录": "已归档"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]):
        # 办理记录只能由链路写入，手工补录会破坏拒绝记录的可信度
        return None, "放行办理记录由审核/挂靠/放行动作自动写入，不能手工登记"
