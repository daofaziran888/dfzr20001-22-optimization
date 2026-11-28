"""承运换单/运输回执迟到的恢复一致性测试。

场景：同一批货已经离库，物流单 W1 的承运确认迟到，值班员从发运页提交换成 W2，
两个办理在两台终端同时到达。验证：

1. 承运换单只改本票实际受理物流单号，原出货对象与已装车码段保持不变；
2. 旧单号仍能定位本票发运，但一次货只有一张可继续跟进的承运单；
3. 承运方响应写入不能把其他货物的码段/单号替换到本单；
4. 重复发运、重复承运换单回执只更新对应办理一次；
5. 已收货发运可查到实际收到的单号与更正轨迹；
6. 尚待回执时旧单是否还能继续交接可查；
7. 重新进入发运页核对实际受理单 → 从原码段查到签收入口 → 分别提交 W1/W2 收货回执，
   收到任一回执后可查另一次请求是 已办/未办/待追回，出货记录不再增加。
"""
from __future__ import annotations

import threading
import unittest
import uuid

from app.services import service_for
from app.store import store


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class ShipmentCarrierRecoveryTest(unittest.TestCase):

    def setUp(self):
        self.svc = service_for("shipment")
        self.trace_svc = service_for("trace_code")
        # 准备一张已确认离库的发运单（带独立批次号与码段），避免与其他测试共享状态
        self.w1 = _unique("W1")
        self.w2 = _unique("W2")
        entry, errors = self.svc.create_entry({
            "收货方": "杭州茶庄",
            "物流单号": self.w1,
            "发运日期": "2026-11-28",
            "承运单位": "顺丰承运",
            "批次号": _unique("BATCH-SHIP"),
        })
        self.assertIsNotNone(entry, errors)
        self.shipment_id = int(entry["id"])
        # 直接确认发运（绕过门禁前置数据要求，仅测试承运域逻辑）
        entry["status"] = "已确认"
        entry["pending"] = False
        self.svc._init_carrier_state(entry)
        self.original_payload = dict(entry)

        # 准备两张已激活码段：本单码段与「其他货物」码段
        trace_rows = store.rows("trace_code")
        own_code = {
            "id": max((int(r.get("id", 0)) for r in trace_rows), default=0) + 1,
            "status": "已确认", "pending": False, "abnormal": False, "frozen": False,
            "起始码号": "1000", "结束码号": "2000",
            "登记编号": _unique("TRAC-OWN"), "shipment_id": self.shipment_id,
            "shipment_no": self.w1,
        }
        other_shipment = {
            "id": max((int(r.get("id", 0)) for r in store.rows("shipment")), default=0) + 1,
            "status": "已确认", "pending": False, "abnormal": False, "frozen": False,
            "收货方": "别家收货方", "物流单号": _unique("OTHER-W"),
            "发运日期": "2026-11-28", "承运单位": "别家物流",
            "登记编号": _unique("SHIP-OTHER"),
        }
        store.rows("shipment").append(other_shipment)
        self.other_shipment_id = int(other_shipment["id"])
        other_code = {
            "id": own_code["id"] + 1,
            "status": "已确认", "pending": False, "abnormal": False, "frozen": False,
            "起始码号": "3000", "结束码号": "4000",
            "登记编号": _unique("TRAC-OTHER"),
            "shipment_id": self.other_shipment_id,
            "shipment_no": other_shipment["物流单号"],
        }
        trace_rows.extend([own_code, other_code])
        self.own_code_id = own_code["id"]
        self.other_code_id = other_code["id"]

    def _entry(self):
        return store.find("shipment", self.shipment_id)

    # 1. 换单只改实际受理单号，出货对象与码段不变
    def test_replace_keeps_shipment_object_and_codes_immutable(self):
        entry, msg, record = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w2, "承运换单", request_id=_unique("req"))
        self.assertIsNotNone(entry, msg)
        self.assertEqual(record["办理结论"], "已办")
        refreshed = self._entry()
        # 当前跟进单已切换
        self.assertEqual(refreshed["当前物流单号"], self.w2)
        self.assertEqual(refreshed["物流单号"], self.w2)
        # 原始出货对象不变
        self.assertEqual(refreshed["原始物流单号"], self.w1)
        self.assertEqual(refreshed["收货方"], "杭州茶庄")
        self.assertEqual(refreshed["批次号"], self.original_payload["批次号"])
        # W1 降级为历史单号
        history = refreshed["历史物流单号"]
        self.assertEqual([h["物流单号"] for h in history], [self.w1])
        # 已装车码段保持原样，未被其他货物码段替换
        own = store.find("trace_code", self.own_code_id)
        other = store.find("trace_code", self.other_code_id)
        self.assertEqual(own["shipment_id"], self.shipment_id)
        self.assertEqual(other["shipment_id"], self.other_shipment_id)
        codes = self.svc.get_trace_codes_for_shipment(self.shipment_id)
        self.assertEqual([c["id"] for c in codes], [self.own_code_id])

    # 2. 旧单号仍可定位，但只有一张可继续跟进的承运单
    def test_old_number_still_locates_but_not_usable(self):
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        located = self.svc.find_shipment_by_tracking(self.w1)
        self.assertIsNotNone(located)
        self.assertEqual(int(located["id"]), self.shipment_id)
        located_w2 = self.svc.find_shipment_by_tracking(self.w2)
        self.assertEqual(int(located_w2["id"]), self.shipment_id)

        usable_w1 = self.svc.old_number_usable(self.shipment_id, self.w1)
        self.assertFalse(usable_w1["usable"])
        self.assertTrue(usable_w1["found"])
        usable_w2 = self.svc.old_number_usable(self.shipment_id, self.w2)
        self.assertTrue(usable_w2["usable"])

    # 3. 其他货物单号不能写入本单
    def test_foreign_tracking_number_rejected(self):
        other_no = store.find("shipment", self.other_shipment_id)["物流单号"]
        entry, msg, record = self.svc.submit_carrier_receipt(
            self.shipment_id, other_no, "承运换单", request_id=_unique("req"))
        self.assertIsNone(entry)
        self.assertEqual(record, {})
        # 本单单号未被污染，请求账本也不记录外单单号
        self.assertEqual(self._entry()["当前物流单号"], self.w1)
        self.assertEqual(self._entry()["承运请求记录"], [])
        # 签收回执同样拒绝外单单号
        entry2, msg2, record2 = self.svc.submit_delivery_receipt(
            self.shipment_id, other_no, request_id=_unique("req"))
        self.assertIsNone(entry2)
        self.assertEqual(record2, {})
        self.assertEqual(self._entry()["承运请求记录"], [])
        # 外单仍只归属原发运，码段关系未被改动
        self.assertEqual(store.find("trace_code", self.other_code_id)["shipment_id"],
                         self.other_shipment_id)

    # 4. 重复换单回执只办理一次（同 request_id 与同单号两种重复）
    def test_duplicate_replace_receipt_applied_once(self):
        rid = _unique("req")
        e1, m1, r1 = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w2, "承运换单", request_id=rid)
        e2, m2, r2 = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w2, "承运换单", request_id=rid)
        self.assertEqual(r1["办理结论"], "已办")
        self.assertEqual(r2["办理结论"], "已办")  # 回放首次结论
        records = self.svc.get_request_status(self.shipment_id)
        self.assertEqual(len(records), 1, "同一 request_id 重复回执只能留痕一次")

        # 无 request_id 时，同单号同类型再报一次 -> 未办，不新增换单
        e3, m3, r3 = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w2, "承运换单")
        self.assertEqual(r3["办理结论"], "未办")
        self.assertEqual(len(self._entry()["历史物流单号"]), 1)

    # 5. 迟到的 W1 承运确认：换单前到达则受理，换单后到达则待追回
    def test_late_w1_confirmation_before_and_after_replace(self):
        # 换单前 W1 确认正常受理
        e, m, r = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w1, "承运确认", request_id=_unique("req"))
        self.assertEqual(r["办理结论"], "已办")
        self.assertEqual(self._entry()["承运状态"], "承运受理中")
        # 重复 W1 确认 -> 未办
        e, m, r = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w1, "承运确认", request_id=_unique("req"))
        self.assertEqual(r["办理结论"], "未办")
        # 换单后 W1 确认迟到 -> 待追回
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        e, m, r = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w1, "承运确认", request_id=_unique("req"))
        self.assertEqual(r["办理结论"], "待追回")
        self.assertEqual(self._entry()["当前物流单号"], self.w2)

    # 6. 两台终端并发提交 W2 换单申请 + W1 迟到确认，结论一致
    def test_concurrent_terminals_only_one_active_carrier(self):
        errors: list[Exception] = []

        def apply_w2():
            try:
                self.svc.apply_carrier_replace(
                    self.shipment_id, self.w2,
                    request_id=_unique("apply"), source_terminal="终端A")
            except Exception as exc:  # pragma: no cover - 并发失败留痕
                errors.append(exc)

        def late_w1():
            try:
                self.svc.submit_carrier_receipt(
                    self.shipment_id, self.w1, "承运确认",
                    request_id=_unique("conf"), source_terminal="终端B")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        t1 = threading.Thread(target=apply_w2)
        t2 = threading.Thread(target=late_w1)
        t1.start(); t2.start(); t1.join(); t2.join()
        self.assertEqual(errors, [])

        # 承运方 W2 换单回执到达后正式生效
        e, m, r = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w2, "承运换单", request_id=_unique("receipt"))
        self.assertEqual(r["办理结论"], "已办")
        entry = self._entry()
        self.assertEqual(entry["当前物流单号"], self.w2)
        # 一次货只有一张可跟进承运单：历史中恰好一张 W1
        self.assertEqual(len(entry["历史物流单号"]), 1)
        self.assertEqual(entry["历史物流单号"][0]["物流单号"], self.w1)

    def test_concurrent_duplicate_replace_apply_collapses(self):
        outcomes: list[str] = []

        def worker(terminal: str):
            _, msg = self.svc.apply_carrier_replace(
                self.shipment_id, self.w2,
                request_id="", source_terminal=terminal)
            outcomes.append(msg)

        threads = [threading.Thread(target=worker, args=(f"终端{i}",)) for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # 同目标单号的在途申请只保留一条
        pending = [a for a in self._entry()["换单申请"]
                   if a["新物流单号"] == self.w2 and a["状态"] == "待承运方回执"]
        self.assertEqual(len(pending), 1)

    # 7. 签收：只能当前单签收，旧单迟到签收待追回，且只签收一次
    def test_delivery_receipts_w1_and_w2(self):
        # 先换单到 W2
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        # 从原码段仍能找到签收入口（码段仍挂本单）
        codes = self.trace_svc.get_codes_by_shipment(self.shipment_id)
        self.assertTrue(any(c["id"] == self.own_code_id for c in codes))

        # 先提交 W1 的收货回执（迟到）-> 待追回，不产生签收
        e, m, r_w1 = self.svc.submit_delivery_receipt(
            self.shipment_id, self.w1, request_id=_unique("deliv"))
        self.assertEqual(r_w1["办理结论"], "待追回")
        self.assertNotEqual(self._entry()["承运状态"], "已签收")

        # 再提交 W2 的收货回执 -> 已办，正式签收
        e, m, r_w2 = self.svc.submit_delivery_receipt(
            self.shipment_id, self.w2, request_id=_unique("deliv"))
        self.assertEqual(r_w2["办理结论"], "已办")
        entry = self._entry()
        self.assertEqual(entry["承运状态"], "已签收")
        self.assertEqual(entry["实际签收单号"], self.w2)

        # 反过来也成立：先 W2 签收后，W1 仍是待追回；重复 W2 是未办
        e, m, r_w1_again = self.svc.submit_delivery_receipt(
            self.shipment_id, self.w1, request_id=_unique("deliv"))
        self.assertEqual(r_w1_again["办理结论"], "待追回")
        e, m, r_w2_again = self.svc.submit_delivery_receipt(
            self.shipment_id, self.w2, request_id=_unique("deliv"))
        self.assertEqual(r_w2_again["办理结论"], "未办")

        # 可查到每次请求的结论
        w1_statuses = [r["办理结论"] for r in
                       self.svc.get_request_status(self.shipment_id, tracking_no=self.w1)]
        w2_statuses = [r["办理结论"] for r in
                       self.svc.get_request_status(self.shipment_id, tracking_no=self.w2)]
        self.assertIn("待追回", w1_statuses)
        self.assertIn("已办", w2_statuses)

    # 8. 已收货后可查实际收到的单号与更正轨迹
    def test_signed_shipment_exposes_actual_number_and_corrections(self):
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        self.svc.submit_delivery_receipt(self.shipment_id, self.w2,
                                         request_id=_unique("req"))
        detail = self.svc.get_carrier_detail(self.shipment_id)
        self.assertEqual(detail["实际签收单号"], self.w2)
        self.assertEqual(detail["原始物流单号"], self.w1)
        self.assertEqual(detail["当前物流单号"], self.w2)
        self.assertEqual(detail["历史物流单号"][0]["物流单号"], self.w1)
        self.assertTrue(detail["旧单仍可定位"])
        # 已签收后旧单不可继续交接
        usable = self.svc.old_number_usable(self.shipment_id, self.w1)
        self.assertFalse(usable["usable"])

    # 9. 整个过程出货记录不增加一票
    def test_no_extra_shipment_row_created(self):
        before = len(store.rows("shipment"))
        self.svc.apply_carrier_replace(self.shipment_id, self.w2, request_id=_unique("req"))
        self.svc.submit_carrier_receipt(self.shipment_id, self.w1, "承运确认",
                                        request_id=_unique("req"))
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        self.svc.submit_delivery_receipt(self.shipment_id, self.w1, request_id=_unique("req"))
        self.svc.submit_delivery_receipt(self.shipment_id, self.w2, request_id=_unique("req"))
        after = len(store.rows("shipment"))
        self.assertEqual(before, after)

    # 10. 新单号若已被别的发运占用，不能换入
    def test_replace_into_occupied_number_rejected(self):
        occupied = store.find("shipment", self.other_shipment_id)["物流单号"]
        entry, msg = self.svc.apply_carrier_replace(self.shipment_id, occupied,
                                                    request_id=_unique("req"))
        self.assertIsNone(entry)
        # 承运方直接回执也拒绝
        e2, m2, record = self.svc.submit_carrier_receipt(
            self.shipment_id, occupied, "承运换单", request_id=_unique("req"))
        self.assertIsNone(e2)
        self.assertEqual(record, {})
        self.assertEqual(self._entry()["当前物流单号"], self.w1)

    # 11. 退回历史单号的迟到换单 -> 待追回，旧单不能重新承接
    def test_replace_back_to_history_number_recoverable(self):
        self.svc.submit_carrier_receipt(self.shipment_id, self.w2, "承运换单",
                                        request_id=_unique("req"))
        e, m, r = self.svc.submit_carrier_receipt(
            self.shipment_id, self.w1, "承运换单", request_id=_unique("req"))
        self.assertEqual(r["办理结论"], "待追回")
        self.assertEqual(self._entry()["当前物流单号"], self.w2)


if __name__ == "__main__":
    unittest.main()
