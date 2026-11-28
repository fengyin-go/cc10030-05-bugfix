"""通关申报领域服务：审核必须落在本港已确认的挂靠上，审核通过即出具港口审核回执。"""
from __future__ import annotations

from typing import Any

from app.services import release
from app.services.base import BaseModuleService
from app.services.cross_module import voyage_exists
from app.store import store


class ClearanceService(BaseModuleService):
    MODULE = "clearance"
    ENTITY = "申报单"
    OPERATION_TERM = "审核申报"
    LIST_FIELDS = [
        "航次编号", "申报类型", "申报港口", "提交时间", "审批状态", "海关编号",
        "有效期", "挂靠记录", "回执编号", "放行状态", "原港口", "原办理结果", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "申报类型", "申报港口"]
    STATUS_ORDER = ["草稿", "待审核", "审核通过", "已失效"]
    ACTION_RULES = {
        "审核申报": "审核通过",
        "退回补充": "草稿",
        "标记失效": "已失效",
        "放入放行收件栏": "审核通过",
        "办理放行": "审核通过",
    }
    NEGATIVE_ACTIONS = ["退回补充", "标记失效"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 基础必填校验
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing

        # 跨模块校验：航次必须存在
        voyage_id = values.get("航次编号", "")
        if voyage_id:
            ok, msg = voyage_exists(voyage_id)
            if not ok:
                return None, f"申报登记失败：{msg}"

        # 挂靠与回执只能由审核链路写入，手工登记值一律丢弃
        entry["挂靠记录"] = ""
        entry["回执编号"] = ""
        entry["审批状态"] = "待审核"
        entry["放行状态"] = ""
        entry["原港口"] = ""
        entry["原办理结果"] = ""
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
        if action == "审核申报":
            return self._approve(entry_id)
        if action == "放入放行收件栏":
            return self._open_inbox(entry_id)
        if action == "办理放行":
            return self._release(entry_id, values)
        return super().run_action(entry_id, action)

    def _approve(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"申报单 {entry_id} 不存在或已归档"

        port = str(entry.get("申报港口", "")).strip()
        voyage_id = entry.get("航次编号", "")
        port_call = release.confirmed_port_call(voyage_id, port)
        if port_call is None:
            # 拒绝记录独立回查：航次、港口、缺少本港确认挂靠都写进审计
            entry["放行状态"] = f"不可放行：{port}无本港确认挂靠"
            release.refresh_inbox_item(entry)
            detail = (
                f"{port} 没有本港确认挂靠，不能出具港口审核回执；"
                f"请先在港口挂靠确认该航次的到港事实"
            )
            release.record_audit(
                "审核申报", clearance=entry, port=port, result="拒绝", detail=detail)
            return None, f"审核失败：{detail}"

        receipt, created = release.issue_receipt(entry, port_call)

        # 审核通过只在拿到回执之后发生，并记录这次放行依据的是哪条挂靠
        entry["status"] = "审核通过"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["审批状态"] = "审核通过"
        entry["挂靠记录"] = str(port_call.get("id", ""))
        entry["回执编号"] = str(receipt.get("回执编号", ""))
        # 拿到回执即可放行；已放行的单据不因重复审核回退
        if entry.get("放行状态") != "已放行":
            entry["放行状态"] = "待放行"
        entry["海关编号"] = entry.get("海关编号") or f"CLR-{entry_id}"
        entry["有效期"] = entry.get("有效期") or "2026-11-30"
        # 首次通过时固化原港口与原办理结果，后续换发仍可回查
        if not entry.get("原港口"):
            entry["原港口"] = port
            entry["原办理结果"] = str(receipt.get("办理结果", ""))
        entry["备注说明"] = (
            f"回执 {receipt.get('回执编号', '')} 绑定挂靠 #{port_call.get('id', '')}"
            f"（确认到港 {release.actual_arrival_of(port_call)}）"
        )

        release.sync_inbox_for_clearance(entry_id)
        release.record_audit(
            "审核申报",
            clearance=entry,
            port=port,
            result="通过",
            detail=(
                f"{'新签发' if created else '复用已有'}回执 {receipt.get('回执编号', '')}，"
                f"放行挂靠 #{port_call.get('id', '')}，到港事实 {release.actual_arrival_of(port_call)}"
            ),
        )
        suffix = "" if created else "（同一事实重复审核，复用原凭据）"
        return entry, (
            f"审核通过：已出具港口审核回执 {receipt.get('回执编号', '')}，"
            f"绑定挂靠 #{port_call.get('id', '')}（{port}，确认到港 "
            f"{release.actual_arrival_of(port_call)}）{suffix}"
        )

    def _open_inbox(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"申报单 {entry_id} 不存在或已归档"

        release.open_inbox_item(entry)
        item = release.refresh_inbox_item(entry)
        port = str(entry.get("申报港口", "")).strip()
        if item.get("status") == release.INBOX_WAITING:
            detail = f"{port} 尚无本港确认挂靠，已收入收件栏但暂不能放行"
            release.record_audit(
                "放入放行收件栏", clearance=entry, port=port, result="拒绝", detail=detail)
            return entry, f"已放入港代放行收件栏：{detail}"
        return entry, f"已放入港代放行收件栏：{item.get('放行结论', '')}"

    def _release(
        self,
        entry_id: int,
        values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"申报单 {entry_id} 不存在或已归档"

        port = str(entry.get("申报港口", "")).strip()
        item = release.open_inbox_item(entry)
        item = release.refresh_inbox_item(entry)

        port_call = release.confirmed_port_call(entry.get("航次编号", ""), port)
        if port_call is None:
            # 换港交凭据也一样：回执只在本港有效，南港没有本港确认挂靠就不能放行
            detail = f"{port} 没有本港确认挂靠，收件不能放行"
            release.refresh_inbox_item(entry)
            release.record_audit(
                "办理放行", clearance=entry, port=port, result="拒绝", detail=detail)
            return None, f"放行失败：{detail}"

        receipt = release.find_receipt(entry_id)
        # 只有收件栏处于「可放行」时才用栏内回执号兜底；待换发的旧号不能当凭据
        receipt_no = str(values.get("回执编号", "") or "").strip()
        if not receipt_no and item.get("status") == release.INBOX_READY:
            receipt_no = str(item.get("回执编号", "")).strip()
        if receipt_no and (receipt is None or receipt.get("回执编号") != receipt_no):
            detail = (
                f"回执 {receipt_no} 不属于{port}申报单 #{entry_id}，"
                f"同一凭据不能跨港直接放行"
            )
            release.record_audit(
                "办理放行", clearance=entry, port=port, result="拒绝", detail=detail)
            return None, f"放行失败：{detail}"

        if receipt is None:
            latest = release.find_latest_receipt(entry_id)
            if latest is not None and latest.get("status") == release.RECEIPT_SUPERSEDED:
                detail = (
                    f"回执 {latest.get('回执编号', '')} 对应到港事实 "
                    f"{latest.get('实际到港', '')} 已失效，挂靠当前确认到港 "
                    f"{release.actual_arrival_of(port_call)}，收件仍在等新到港事实，需重新审核换发回执"
                )
                release.refresh_inbox_item(entry)
                release.record_audit(
                    "办理放行", clearance=entry, port=port, result="拒绝", detail=detail)
                return None, f"放行失败：{detail}"
            detail = f"{port} 挂靠已确认，但尚未取得港口审核回执，不能放行"
            release.record_audit(
                "办理放行", clearance=entry, port=port, result="拒绝", detail=detail)
            return None, f"放行失败：{detail}"

        if release.receipt_is_stale(receipt, port_call):
            detail = (
                f"回执 {receipt.get('回执编号', '')} 对应到港事实 "
                f"{receipt.get('实际到港', '')}，与挂靠 #{port_call.get('id', '')} 当前确认到港 "
                f"{release.actual_arrival_of(port_call)} 不一致，收件仍在等新到港事实"
            )
            release.refresh_inbox_item(entry)
            release.record_audit(
                "办理放行", clearance=entry, port=port, result="拒绝", detail=detail)
            return None, f"放行失败：{detail}"

        # 放行成功：回执、挂靠、申报三者对齐
        item["status"] = release.INBOX_RELEASED
        item["pending"] = False
        item["abnormal"] = False
        item["挂靠记录"] = str(port_call.get("id", ""))
        item["回执编号"] = str(receipt.get("回执编号", ""))
        entry["放行状态"] = "已放行"
        entry["挂靠记录"] = str(port_call.get("id", ""))

        conclusion = release.inbox_conclusion(entry)
        item["放行结论"] = conclusion
        entries = [str(port_call.get("id", ""))]
        receipt.setdefault("放行记录", str(entry_id))
        release.record_audit(
            "办理放行", clearance=entry, port=port, result="通过",
            detail=f"{conclusion}（放行挂靠 #{', #'.join(entries)}）",
        )
        return entry, f"放行成功：{conclusion}"

    def list_entries(self, **kwargs: Any):
        items, total = super().list_entries(**kwargs)
        for row in items:
            # 放行状态每次按当前回执与挂靠事实重算，避免持久化字段停留在审核当时的结论
            if row.get("status") != "审核通过":
                continue
            port_call = release.confirmed_port_call(
                row.get("航次编号", ""), row.get("申报港口", ""))
            receipt = release.find_receipt(row.get("id", ""))
            latest = release.find_latest_receipt(row.get("id", "")) if receipt is None else receipt
            if row.get("放行状态") == "已放行":
                continue
            if port_call is None:
                row["放行状态"] = "不可放行：无本港确认挂靠"
            elif receipt is None and latest is not None:
                row["放行状态"] = "不可放行：回执待换发"
            elif receipt is None:
                row["放行状态"] = "不可放行：无回执"
            elif release.receipt_is_stale(receipt, port_call):
                row["放行状态"] = "不可放行：回执待换发"
            else:
                row["放行状态"] = "待放行"
        return items, total
