"""港代放行领域链路：挂靠事实 → 港口审核回执 → 现场放行收件。

这里的规则保证「审核申报」与「实际靠港」不再脱节：

1. 港口审核回执只在**本港已确认挂靠**且该挂靠的到港事实与申报港口一致时签发；
2. 回执绑定签发生效时的挂靠事实版本（``到港事实序号``），
   挂靠之后补报/更正到港时间，旧回执立即标记为「待换发」，不能直接放行；
3. 同一申报对同一版挂靠事实重复审核只产生一份有效凭据（幂等）；
4. 放行收件栏按港口建箱：只有拿到本港有效回执的申报才能进入「可放行」，
   没有本港确认挂靠的申报留在「待补挂靠」，不能放行；
5. 回执是港口级凭据，可交给同港另一笔申报继续放行，但换港后必须重新核对
   该港自己的确认挂靠。
"""
from __future__ import annotations

from typing import Any

from app.store import store

PORT_RECEIPT_MODULE = "port_receipt"
RELEASE_INBOX_MODULE = "release_inbox"
RELEASE_AUDIT_MODULE = "release_audit"

# 回执状态
RECEIPT_VALID = "有效"
RECEIPT_SUPERSEDED = "待换发"

# 放行收件箱状态
INBOX_READY = "可放行"
INBOX_WAITING = "待补挂靠"
INBOX_BLOCKED = "已阻断"
INBOX_RELEASED = "已放行"


def _rows(module: str) -> list[dict[str, Any]]:
    return store.rows(module)


def _next_id(module: str) -> int:
    return max((int(row.get("id", 0)) for row in _rows(module)), default=0) + 1


def port_calls_for_voyage(voyage_id: str | int) -> list[dict[str, Any]]:
    """按航次取全部挂靠，按登记顺序（id）排列。"""
    rows = [
        row for row in _rows("port_call")
        if str(row.get("航次编号", "")) == str(voyage_id)
    ]
    rows.sort(key=lambda row: int(row.get("id", 0)))
    return rows


def confirmed_port_call(voyage_id: str | int, port: str) -> dict[str, Any] | None:
    """取某航次在某港口**已确认**的挂靠；没有确认挂靠时返回 None。

    这是「本港确认挂靠」的唯一判定入口：只有港方执行过「确认挂靠」，
    并且到港事实已经落库的挂靠才符合条件。
    """
    port = str(port or "").strip()
    if not port:
        return None
    matched = [
        row for row in port_calls_for_voyage(voyage_id)
        if str(row.get("挂靠港口", "")).strip() == port
        and row.get("status") in ("已确认", "已离港")
        and str(row.get("确认到港", "")).strip()
    ]
    if not matched:
        return None
    # 后登记的挂靠优先（同一港口多次靠泊时以最新一次为准）
    return matched[-1]


def actual_arrival_of(port_call: dict[str, Any]) -> str:
    """挂靠当前生效的实际到港时刻。"""
    return str(port_call.get("实际到港", "") or "").strip()


def arrival_fact_version(port_call: dict[str, Any]) -> int:
    """挂靠到港事实版本号；每次确认/更正都会递增。"""
    try:
        return int(port_call.get("到港事实序号", 0) or 0)
    except (TypeError, ValueError):
        return 0


def find_receipt(clearance_id: str | int, *, valid_only: bool = True) -> dict[str, Any] | None:
    """按申报查找回执。"""
    matched = [
        row for row in _rows(PORT_RECEIPT_MODULE)
        if str(row.get("申报单号", "")) == str(clearance_id)
        and (not valid_only or row.get("status") == RECEIPT_VALID)
    ]
    if not matched:
        return None
    return matched[-1]


def find_latest_receipt(clearance_id: str | int) -> dict[str, Any] | None:
    """按申报取最近一份回执（含待换发），用于解释「为什么现在不能放行」。"""
    matched = [
        row for row in _rows(PORT_RECEIPT_MODULE)
        if str(row.get("申报单号", "")) == str(clearance_id)
    ]
    if not matched:
        return None
    return matched[-1]


def receipt_numbers_for_port_call(port_call: dict[str, Any]) -> list[str]:
    """列出绑定到该挂靠、且仍有效的回执编号，用于从挂靠反查放行依据。"""
    return [
        str(row.get("回执编号", ""))
        for row in _rows(PORT_RECEIPT_MODULE)
        if str(row.get("挂靠记录", "")) == str(port_call.get("id", ""))
        and row.get("status") == RECEIPT_VALID
    ]


def receipt_is_stale(receipt: dict[str, Any], port_call: dict[str, Any] | None) -> bool:
    """回执是否已落后于挂靠当前到港事实。"""
    if port_call is None:
        return True
    if str(receipt.get("挂靠记录", "")) != str(port_call.get("id", "")):
        return True
    return int(receipt.get("挂靠事实序号", -1)) != arrival_fact_version(port_call)


def issue_receipt(
    clearance: dict[str, Any],
    port_call: dict[str, Any],
    *,
    operator: str = "港口代理",
) -> tuple[dict[str, Any], bool]:
    """为「本港已确认挂靠」签发港口审核回执；返回 (回执, 是否新建)。

    幂等：同一申报 + 同一挂靠 + 同一到港事实版本只保留一份有效回执。
    """
    clearance_id = str(clearance.get("id", ""))
    version = arrival_fact_version(port_call)
    for row in _rows(PORT_RECEIPT_MODULE):
        if (
            str(row.get("申报单号", "")) == clearance_id
            and str(row.get("挂靠记录", "")) == str(port_call.get("id", ""))
            and int(row.get("挂靠事实序号", -1)) == version
            and row.get("status") == RECEIPT_VALID
        ):
            return row, False

    # 同一申报此前的有效回执因挂靠事实变化而失效，标记为待换发
    for row in _rows(PORT_RECEIPT_MODULE):
        if str(row.get("申报单号", "")) == clearance_id and row.get("status") == RECEIPT_VALID:
            if receipt_is_stale(row, port_call):
                row["status"] = RECEIPT_SUPERSEDED

    receipt = {
        "id": _next_id(PORT_RECEIPT_MODULE),
        "status": RECEIPT_VALID,
        "pending": False,
        "abnormal": False,
        "回执编号": f"PRT-{clearance.get('申报港口', '')}-{clearance_id}-{version}",
        "航次编号": clearance.get("航次编号", ""),
        "申报港口": clearance.get("申报港口", ""),
        "申报单号": clearance_id,
        "挂靠记录": str(port_call.get("id", "")),
        "确认到港": port_call.get("确认到港") or actual_arrival_of(port_call),
        "实际到港": actual_arrival_of(port_call),
        "挂靠事实序号": version,
        "办理结果": f"准予在{clearance.get('申报港口', '')}办理放行",
        "签发时间": "2026-11-28T09:40",
        "办理人员": operator,
        "备注说明": "",
    }
    _rows(PORT_RECEIPT_MODULE).append(receipt)
    return receipt, True


def supersede_receipts_for_port_call(port_call: dict[str, Any], reason: str) -> list[dict[str, Any]]:
    """挂靠事实变化时把依赖旧事实的回执标记为待换发，并同步收件栏。"""
    affected: list[dict[str, Any]] = []
    for row in _rows(PORT_RECEIPT_MODULE):
        if (
            str(row.get("挂靠记录", "")) == str(port_call.get("id", ""))
            and row.get("status") == RECEIPT_VALID
            and int(row.get("挂靠事实序号", -1)) != arrival_fact_version(port_call)
        ):
            row["status"] = RECEIPT_SUPERSEDED
            row["备注说明"] = reason
            affected.append(row)
            sync_inbox_for_clearance(row.get("申报单号", ""))
    return affected


def open_inbox_item(clearance: dict[str, Any]) -> dict[str, Any]:
    """把申报放进港代放行收件栏；已存在则复用同一条。"""
    clearance_id = str(clearance.get("id", ""))
    for row in _rows(RELEASE_INBOX_MODULE):
        if str(row.get("申报单号", "")) == clearance_id:
            return row

    item = {
        "id": _next_id(RELEASE_INBOX_MODULE),
        "status": INBOX_WAITING,
        "pending": True,
        "abnormal": False,
        "航次编号": clearance.get("航次编号", ""),
        "申报港口": clearance.get("申报港口", ""),
        "申报单号": clearance_id,
        "挂靠记录": "",
        "回执编号": "",
        "确认到港": "",
        "放行依据": "",
        "放行结论": "",
        "办理窗口": "港代放行收件栏",
        "备注说明": "",
    }
    _rows(RELEASE_INBOX_MODULE).append(item)
    return item


def refresh_inbox_item(clearance: dict[str, Any]) -> dict[str, Any]:
    """按当前回执/挂靠状态重算收件栏条目，并保留已放行结果。"""
    item = open_inbox_item(clearance)
    if item.get("status") == INBOX_RELEASED:
        return item

    port = str(clearance.get("申报港口", "")).strip()
    port_call = confirmed_port_call(clearance.get("航次编号", ""), port)
    receipt = find_receipt(clearance.get("id", ""))

    if port_call is None:
        item["status"] = INBOX_WAITING
        item["pending"] = True
        item["abnormal"] = False
        item["挂靠记录"] = ""
        item["回执编号"] = ""
        item["确认到港"] = ""
        item["放行依据"] = ""
        item["放行结论"] = f"{port}没有本港确认挂靠，不能放行"
        return item

    item["挂靠记录"] = str(port_call.get("id", ""))
    item["确认到港"] = actual_arrival_of(port_call)
    if receipt is None:
        latest = find_latest_receipt(clearance.get("id", ""))
        if latest is not None and latest.get("status") == RECEIPT_SUPERSEDED:
            # 旧回执因到港事实更正而失效：收件仍在等新到港事实
            item["status"] = INBOX_BLOCKED
            item["pending"] = True
            item["abnormal"] = False
            item["回执编号"] = str(latest.get("回执编号", ""))
            item["放行依据"] = f"旧回执到港事实 {latest.get('实际到港', '')}"
            item["放行结论"] = (
                f"收件仍在等新到港事实：回执 {latest.get('回执编号', '')} 对应到港事实 "
                f"{latest.get('实际到港', '')} 已失效，挂靠当前确认到港 "
                f"{actual_arrival_of(port_call)}，需按新事实重新审核换发回执"
            )
            return item
        item["status"] = INBOX_WAITING
        item["pending"] = True
        item["abnormal"] = False
        item["回执编号"] = ""
        item["放行依据"] = ""
        item["放行结论"] = f"{port}挂靠已确认（到港 {actual_arrival_of(port_call)}），等待港口审核回执"
        return item

    if receipt_is_stale(receipt, port_call):
        item["status"] = INBOX_BLOCKED
        item["pending"] = True
        item["abnormal"] = False
        item["回执编号"] = str(receipt.get("回执编号", ""))
        item["放行依据"] = f"旧回执到港事实 {receipt.get('实际到港', '')}"
        item["放行结论"] = (
            f"收件仍在等新到港事实：回执对应到港事实 {receipt.get('实际到港', '')}，"
            f"挂靠已更正为 {actual_arrival_of(port_call)}，需按新事实重新审核换发回执"
        )
        return item

    item["status"] = INBOX_READY
    item["pending"] = True
    item["abnormal"] = False
    item["回执编号"] = str(receipt.get("回执编号", ""))
    item["放行依据"] = f"确认到港 {actual_arrival_of(port_call)}"
    item["放行结论"] = inbox_conclusion_for(
        port, actual_arrival_of(port_call), str(receipt.get("回执编号", "")), released=False)
    return item


def inbox_conclusion_for(
    port: str,
    arrival: str,
    receipt_no: str,
    *,
    released: bool,
) -> str:
    """放行面板对外的统一结论文案：明确依据哪次到港事实。"""
    verb = "已放行" if released else "可放行"
    return f"{verb}：允许沿 {arrival} 到港事实在{port}办理放行（回执 {receipt_no}）"


def inbox_conclusion(clearance: dict[str, Any]) -> str:
    """已放行收件的结论文案。"""
    port = str(clearance.get("申报港口", "")).strip()
    port_call = confirmed_port_call(clearance.get("航次编号", ""), port)
    receipt = find_receipt(clearance.get("id", ""))
    arrival = actual_arrival_of(port_call) if port_call else ""
    return inbox_conclusion_for(
        port, arrival, str((receipt or {}).get("回执编号", "")), released=True)


def sync_inboxes_for_port_call(port_call: dict[str, Any]) -> list[dict[str, Any]]:
    """挂靠确认/更正后，同步该航次该港口所有已开箱申报的放行状态。"""
    synced: list[dict[str, Any]] = []
    port = str(port_call.get("挂靠港口", "")).strip()
    for clearance in _rows("clearance"):
        if (
            str(clearance.get("航次编号", "")) == str(port_call.get("航次编号", ""))
            and str(clearance.get("申报港口", "")).strip() == port
        ):
            item = sync_inbox_for_clearance(clearance.get("id", ""))
            if item is not None:
                synced.append(item)
    return synced


def sync_inbox_for_clearance(clearance_id: str | int) -> dict[str, Any] | None:
    """按申报单号同步收件栏；未进箱的申报不主动开箱。"""
    try:
        numeric_id = int(clearance_id)
    except (TypeError, ValueError):
        return None
    for item in _rows(RELEASE_INBOX_MODULE):
        if str(item.get("申报单号", "")) == str(clearance_id):
            clearance = store.find("clearance", numeric_id)
            if clearance is None:
                return item
            return refresh_inbox_item(clearance)
    return None


def audit_rows(port: str = "", result: str = "") -> list[dict[str, Any]]:
    """按港口/结果筛选办理记录，最新在前。"""
    rows = [
        row for row in _rows(RELEASE_AUDIT_MODULE)
        if (not port or str(row.get("申报港口", "")) == port)
        and (not result or str(row.get("办理结果", "")) == result)
    ]
    return list(reversed(rows))


def record_audit(
    action: str,
    *,
    port: str,
    result: str,
    detail: str,
    clearance: dict[str, Any] | None = None,
    subject: str = "",
) -> dict[str, Any]:
    """把每一次审核/放行尝试落审计，供拒绝记录回查。

    ``clearance`` 是申报单；挂靠类动作没有申报单时用 ``subject`` 记录对象编号。
    """
    row = {
        "id": _next_id(RELEASE_AUDIT_MODULE),
        "status": "成功" if result == "通过" else "拒绝",
        "pending": False,
        "abnormal": result != "通过",
        "动作": action,
        "航次编号": (clearance or {}).get("航次编号", ""),
        "申报港口": port,
        "申报单号": str((clearance or {}).get("id", "") or ""),
        "办理对象": subject,
        "办理结果": result,
        "说明": detail,
        "发生时间": "2026-11-28T09:40",
    }
    _rows(RELEASE_AUDIT_MODULE).append(row)
    return row

