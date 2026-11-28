"""V8 北港/南港放行链路测试：审核申报必须与本港确认挂靠、到港事实、回执一致。"""
from __future__ import annotations

import pytest

from app.schemas import ActionPayload, EntryPayload
from app.services.clearance import ClearanceService
from app.services.port_call import PortCallService
from app.services.release import (
    INBOX_BLOCKED,
    INBOX_READY,
    INBOX_WAITING,
    RECEIPT_SUPERSEDED,
    RECEIPT_VALID,
    confirmed_port_call,
    find_receipt,
)
from app.store import store

VOYAGE_V8 = "8"
NORTH = "北港"
SOUTH = "南港"


@pytest.fixture()
def seeded():
    """每个用例重置 V8 场景，避免内存仓库跨用例污染。"""
    from app import seed

    for module in ("port_call", "clearance", "port_receipt", "release_inbox", "release_audit"):
        store._tables[module] = [dict(row) for row in seed.SEED_ROWS[module]]
    yield


def _clearance(port: str) -> dict:
    for row in store.rows("clearance"):
        if str(row.get("航次编号")) == VOYAGE_V8 and row.get("申报港口") == port:
            return row
    raise AssertionError(f"缺少 {port} 申报")


def _port_call(port: str) -> dict:
    for row in store.rows("port_call"):
        if str(row.get("航次编号")) == VOYAGE_V8 and row.get("挂靠港口") == port:
            return row
    raise AssertionError(f"缺少 {port} 挂靠")


def _inbox(clearance_id: str) -> dict:
    for row in store.rows("release_inbox"):
        if str(row.get("申报单号")) == str(clearance_id):
            return row
    raise AssertionError(f"缺少申报单 {clearance_id} 的收件")


def _rejections(port: str) -> list[dict]:
    return [
        row for row in store.rows("release_audit")
        if row.get("申报港口") == port and row.get("办理结果") == "拒绝"
    ]


class TestClearanceWithoutConfirmedPortCall:
    def test_approve_without_port_call_is_rejected_and_audited(self, seeded):
        svc = ClearanceService()
        north = _clearance(NORTH)
        entry, msg = svc.run_action(north["id"], "审核申报")
        assert entry is None, msg
        assert "没有本港确认挂靠" in msg
        assert north["status"] != "审核通过"
        assert find_receipt(north["id"]) is None
        rejections = _rejections(NORTH)
        assert rejections and rejections[-1]["申报单号"] == str(north["id"])
        assert "没有本港确认挂靠" in rejections[-1]["说明"]

    def test_put_into_inbox_without_port_call_stays_waiting(self, seeded):
        svc = ClearanceService()
        north = _clearance(NORTH)
        entry, msg = svc.run_action(north["id"], "放入放行收件栏")
        assert entry is not None
        item = _inbox(north["id"])
        assert item["status"] == INBOX_WAITING
        assert "没有本港确认挂靠" in item["放行结论"]

    def test_release_without_port_call_rejected(self, seeded):
        svc = ClearanceService()
        north = _clearance(NORTH)
        entry, msg = svc.run_action(north["id"], "办理放行")
        assert entry is None
        assert "没有本港确认挂靠" in msg

    def test_south_release_rejected_even_with_north_receipt(self, seeded):
        """南港没有本港确认挂靠：把北港凭据交过去也不能放行。"""
        port_svc = PortCallService()
        port_svc.run_action(_port_call(NORTH)["id"], "确认挂靠", {"确认到港": "08:00"})
        clearance_svc = ClearanceService()
        north = _clearance(NORTH)
        clearance_svc.run_action(north["id"], "审核申报")
        receipt = find_receipt(north["id"])
        assert receipt is not None

        south = _clearance(SOUTH)
        entry, msg = clearance_svc.run_action(
            south["id"], "办理放行", {"回执编号": receipt["回执编号"]})
        assert entry is None
        assert "没有本港确认挂靠" in msg
        assert south["status"] != "审核通过"
        assert _inbox(south["id"])["status"] == INBOX_WAITING
        assert confirmed_port_call(VOYAGE_V8, SOUTH) is None


class TestConfirmAndCorrectArrival:
    def test_confirm_north_at_0800(self, seeded):
        svc = PortCallService()
        north = _port_call(NORTH)
        entry, msg = svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        assert entry is not None, msg
        assert north["status"] == "已确认"
        assert north["确认到港"] == "08:00"
        assert north["到港事实序号"] == 1
        assert north["到港回执"] == f"ARR-{north['id']}-1"

    def test_duplicate_confirm_does_not_bump_version(self, seeded):
        svc = PortCallService()
        north = _port_call(NORTH)
        svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        entry, msg = svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        assert entry is None
        assert "更正到港" in msg
        assert north["到港事实序号"] == 1

    def test_correct_arrival_to_0930_supersedes_receipt(self, seeded):
        port_svc = PortCallService()
        north = _port_call(NORTH)
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})

        clearance_svc = ClearanceService()
        north_clearance = _clearance(NORTH)
        entry, _ = clearance_svc.run_action(north_clearance["id"], "审核申报")
        assert entry is not None
        old = find_receipt(north_clearance["id"])
        assert old["status"] == RECEIPT_VALID
        assert old["实际到港"] == "08:00"

        entry, msg = port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})
        assert entry is not None, msg
        assert north["确认到港"] == "09:30"
        assert north["到港更正记录"] == "08:00→09:30"
        assert north["到港事实序号"] == 2
        assert old["status"] == RECEIPT_SUPERSEDED
        assert find_receipt(north_clearance["id"]) is None

    def test_same_correction_twice_is_idempotent(self, seeded):
        port_svc = PortCallService()
        north = _port_call(NORTH)
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})
        entry, msg = port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})
        assert entry is not None
        assert "未生成新版本" in msg
        assert north["到港事实序号"] == 2


class TestFullNorthReleaseFlow:
    def test_north_flow_end_to_end(self, seeded):
        port_svc = PortCallService()
        clearance_svc = ClearanceService()
        north = _port_call(NORTH)
        north_clearance = _clearance(NORTH)

        # 1. 先放进收件栏：没有本港确认挂靠，无法放行
        clearance_svc.run_action(north_clearance["id"], "放入放行收件栏")
        assert _inbox(north_clearance["id"])["status"] == INBOX_WAITING

        # 2. 审核被拒，形成缺挂靠的拒绝记录
        entry, msg = clearance_svc.run_action(north_clearance["id"], "审核申报")
        assert entry is None
        assert _rejections(NORTH)
        assert _inbox(north_clearance["id"])["status"] == INBOX_WAITING

        # 3. 确认 08:00 挂靠，并送 09:30 更正
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        entry, msg = port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})
        assert entry is not None
        assert north["到港事实序号"] == 2

        # 4. 收件仍等新到港事实：挂靠已确认但还没有回执
        item = _inbox(north_clearance["id"])
        assert item["status"] == INBOX_WAITING
        assert "09:30" in item["放行结论"]

        # 5. 按新事实审核，返回回执
        entry, msg = clearance_svc.run_action(north_clearance["id"], "审核申报")
        assert entry is not None, msg
        receipt = find_receipt(north_clearance["id"])
        assert receipt is not None
        assert receipt["实际到港"] == "09:30"
        assert receipt["挂靠记录"] == str(north["id"])
        assert receipt["挂靠事实序号"] == 2
        assert north_clearance["挂靠记录"] == str(north["id"])

        # 6. 打开北港收件面板继续这笔放行请求
        item = _inbox(north_clearance["id"])
        assert item["status"] == INBOX_READY
        assert receipt["回执编号"] in item["放行结论"]
        assert "09:30" in item["放行结论"]

        entry, msg = clearance_svc.run_action(north_clearance["id"], "办理放行")
        assert entry is not None, msg
        item = _inbox(north_clearance["id"])
        assert item["status"] == "已放行"
        assert north_clearance["放行状态"] == "已放行"
        assert "09:30" in item["放行结论"]

        # 放行结果回查原港口与原办理结果
        assert north_clearance["原港口"] == NORTH
        assert "准予在北港办理放行" in north_clearance["原办理结果"]

    def test_release_stale_receipt_before_reapproval_is_blocked(self, seeded):
        port_svc = PortCallService()
        clearance_svc = ClearanceService()
        north = _port_call(NORTH)
        north_clearance = _clearance(NORTH)
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        clearance_svc.run_action(north_clearance["id"], "审核申报")
        port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})

        entry, msg = clearance_svc.run_action(north_clearance["id"], "办理放行")
        assert entry is None
        assert "等新到港事实" in msg
        item = _inbox(north_clearance["id"])
        assert item["status"] == INBOX_BLOCKED
        assert "09:30" in item["放行结论"]

    def test_duplicate_approval_issues_one_receipt(self, seeded):
        port_svc = PortCallService()
        clearance_svc = ClearanceService()
        north = _port_call(NORTH)
        north_clearance = _clearance(NORTH)
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})

        first, msg1 = clearance_svc.run_action(north_clearance["id"], "审核申报")
        second, msg2 = clearance_svc.run_action(north_clearance["id"], "审核申报")
        assert first is not None and second is not None
        assert "复用原凭据" in msg2
        receipts = [
            row for row in store.rows("port_receipt")
            if str(row.get("申报单号")) == str(north_clearance["id"])
            and row.get("status") == RECEIPT_VALID
        ]
        assert len(receipts) == 1
        assert receipts[0]["挂靠事实序号"] == 2


class TestAuditApiPayload:
    def test_action_payload_carries_arrival_fact(self):
        payload = ActionPayload(action="更正到港", values={"实际到港": "09:30"})
        assert payload.values["实际到港"] == "09:30"

    def test_clearance_list_hides_unreleaseable_approval(self, seeded):
        port_svc = PortCallService()
        clearance_svc = ClearanceService()
        north = _port_call(NORTH)
        north_clearance = _clearance(NORTH)
        port_svc.run_action(north["id"], "确认挂靠", {"确认到港": "08:00"})
        clearance_svc.run_action(north_clearance["id"], "审核申报")
        port_svc.run_action(north["id"], "更正到港", {"实际到港": "09:30"})

        items, _ = clearance_svc.list_entries(page=1, size=50)
        listed = next(row for row in items if row["id"] == north_clearance["id"])
        assert listed["status"] == "审核通过"
        assert listed["放行状态"] == "不可放行：回执待换发"


class TestApiContract:
    """路由层契约：动作携带 values，登记失败返回可读原因。"""

    def test_approve_api_rejects_missing_port_call(self, seeded):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        response = client.post("/api/clearance/4/actions", json={"action": "审核申报"})
        body = response.json()
        assert response.status_code == 200
        assert body["ok"] is False
        assert "没有本港确认挂靠" in body["message"]

    def test_correct_arrival_api_accepts_values(self, seeded):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        client.post("/api/port_call/4/actions",
                    json={"action": "确认挂靠", "values": {"确认到港": "08:00"}})
        response = client.post(
            "/api/port_call/4/actions",
            json={"action": "更正到港", "values": {"实际到港": "09:30"}},
        )
        body = response.json()
        assert body["ok"] is True
        assert body["entry"]["确认到港"] == "09:30"

    def test_manual_receipt_create_rejected_with_reason(self, seeded):
        from fastapi.testclient import TestClient

        from app.main import app

        client = TestClient(app)
        response = client.post("/api/port_receipt", json={"values": {"航次编号": "8"}})
        body = response.json()
        assert body["ok"] is False
        assert "自动签发" in body["message"]
