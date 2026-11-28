"""发运交接领域服务：确认发运信息，校验收货方与物流信息完整性，关联溯源码段。

在确认发运之外，本服务还承载「承运换单回执」的恢复一致性逻辑：

- 货已离库，原出货对象与已装车码段不可变，承运换单只改本票发运实际受理的物流单号；
- 一张发运单同一时刻只允许有一张可继续跟进的承运单（当前物流单号），
  旧单号降级为历史单号但仍可定位本票发运；
- 承运方确认/换单回执迟到、或两台终端同时办理时，靠写锁 + 业务幂等键串行化，
  重复回执只更新其对应的实际办理一次，且绝不允许把其他货物的码段替换到本单；
- 签收回执只能落在当前承运单上，迟到的旧单回执进入待追回；
- 每个到达的请求（W1/W2）都可查到 已办 / 未办 / 待追回 状态。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 承运请求/回执的办理结论
REQUEST_DONE = "已办"        # 该请求对应的办理真正生效了一次
REQUEST_NOT_DONE = "未办"    # 重复/迟到请求，未再产生办理
REQUEST_RECOVER = "待追回"   # 落在非当前承运单上的回执，需要向承运方追回

# 承运单当前状态
CARRIER_PENDING = "待承运方回执"
CARRIER_ACTIVE = "承运受理中"
CARRIER_REPLACED = "已换单"
CARRIER_REJECTED = "承运方拒绝"
CARRIER_SIGNED = "已签收"


class ShipmentService(BaseModuleService):
    MODULE = "shipment"
    ENTITY = "发运单"
    OPERATION_TERM = "确认发运"
    LIST_FIELDS = ["收货方", "物流单号", "发运日期", "承运单位", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["收货方", "物流单号", "发运日期", "承运单位"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认发运": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    # ── 通用登记校验 ──

    def validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors = []
        tracking_no = str(values.get("物流单号", "")).strip()
        if tracking_no:
            existing = [r for r in store.rows(self.MODULE)
                        if r.get("status") == "已确认"
                        and tracking_no in self._all_known_numbers(r)]
            if existing:
                errors.append(f"物流单号 {tracking_no} 已被发运单 {existing[0].get('id')} 占用")
        return errors

    # ── 确认发运门禁（沿用原有规则，并在确认时初始化承运受理状态）──

    def on_confirm(self, entry: dict[str, Any], action: str) -> tuple[bool, str | None]:
        """发运确认前必须经过门禁。"""
        if action == "确认发运":
            batch_no = entry.get("批次号", "")
            if batch_no:
                # 检测报告门禁
                all_testing = [r for r in store.rows("testing") if r.get("status") == "已确认"]
                if not all_testing:
                    return False, "缺少已签收的检测报告，不允许确认发运"

                # 认证资质门禁（有效期检查）
                from datetime import datetime
                all_cert = [r for r in store.rows("certification") if r.get("status") == "已确认"]
                valid_cert = False
                for c in all_cert:
                    try:
                        expiry = str(c.get("有效期至", ""))[:10]
                        if datetime.strptime(expiry, "%Y-%m-%d") >= datetime.now():
                            valid_cert = True
                            break
                    except ValueError:
                        continue
                if not valid_cert:
                    return False, "缺少有效期内的认证资质证书，不允许确认发运"

                # 溯源码段已激活
                trace_codes = [r for r in store.rows("trace_code") if r.get("status") == "已确认"]
                if not trace_codes:
                    return False, "缺少已激活的溯源码段，不允许确认发运"

                # 包装已确认
                lineage = store.get_batch_lineage_nodes(batch_no)
                for n in lineage:
                    if n["module"] == "packing":
                        pack_entry = store.find("packing", n["entry_id"])
                        if pack_entry and pack_entry.get("status") != "已确认":
                            return False, "该批次的包装规格尚未确认，请先确认包装后再发运"

                # 冻结检查
                for n in lineage:
                    if store.is_frozen(n["module"], n["entry_id"]):
                        reason = store.get_frozen_reason(n["module"], n["entry_id"])
                        return False, f"批次中存在冻结记录（{reason}），不允许发运"
        return True, None

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """通用动作外，在「确认发运」真正生效时初始化承运受理账本。"""
        entry = store.find(self.MODULE, entry_id)
        before_status = entry.get("status") if entry else None
        result, message = super().run_action(entry_id, action)
        if (result is not None and action == "确认发运"
                and before_status != "已确认" and result.get("status") == "已确认"):
            self._init_carrier_state(result)
        return result, message

    # ── 承运换单 / 回执（核心恢复一致性）──

    def submit_carrier_receipt(
        self,
        entry_id: int,
        tracking_no: str,
        receipt_kind: str,
        *,
        request_id: str = "",
        source_terminal: str = "",
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """受理一次承运方回执（承运确认或承运换单）。

        返回 ``(entry, message, request_record)``。``entry`` 为 None 表示业务拒绝；
        无论是否生效，请求都会留痕，可通过 :meth:`get_request_status` 追踪。
        全程在写锁内串行执行，保证两台终端同时到达时结论一致。
        """
        tracking_no = str(tracking_no or "").strip()
        receipt_kind = str(receipt_kind or "").strip()
        request_id = str(request_id or "").strip()

        with store.locked():
            # 传输层幂等：同一 request_id 的重试只回放首次结论
            if request_id:
                cached = store.check_idempotent(self._idem_key(entry_id, request_id))
                if cached:
                    record = dict(cached["request"])
                    return cached.get("entry"), f"幂等：{cached.get('message', '该回执已办理')}", record

            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档", {}
            if receipt_kind not in ("承运确认", "承运换单"):
                return None, f"未知承运回执类型：{receipt_kind}", {}
            if not tracking_no:
                return None, "承运回执缺少物流单号", {}
            if entry.get("status") != "已确认":
                return None, f"{self.ENTITY}尚未确认发运，不能受理承运回执", {}

            self._init_carrier_state(entry)
            requests: list[dict[str, Any]] = entry["承运请求记录"]

            # 归属校验优先：已被其他发运占用的单号绝不允许写入本单（防止把其他货物的
            # 单号/码段替换到本单）；拒绝的请求只记事件日志，不进本单请求账本，
            # 否则外单单号会被误判为本票已知单号。换单回执可引入全新单号。
            owner = self.find_shipment_by_tracking(tracking_no)
            if owner is not None and int(owner.get("id", 0)) != entry_id:
                store.log_event(self.MODULE, entry_id, "carrier_request_rejected",
                                {"tracking_no": tracking_no, "kind": receipt_kind,
                                 "reason": "单号已属于其他发运", "request_id": request_id})
                return None, f"物流单号 {tracking_no} 已属于其他发运，承运方响应不能写入本单", {}
            if owner is None and receipt_kind != "承运换单":
                store.log_event(self.MODULE, entry_id, "carrier_request_rejected",
                                {"tracking_no": tracking_no, "kind": receipt_kind,
                                 "reason": "单号与本票发运无关", "request_id": request_id})
                return None, f"物流单号 {tracking_no} 与本票发运无关，承运确认不能写入本单", {}

            # 业务幂等：
            # - 同 request_id 重试：传输层重放，不新增留痕，直接回放原结论；
            # - 无 request_id 但同单号同类型回执已生效过：新增一条「未办」留痕，不再更新办理
            if request_id:
                prior = next((r for r in requests if r.get("request_id") == request_id), None)
                if prior is not None:
                    return entry, (f"该{receipt_kind}回执已办理过（原结论：{prior['办理结论']}），"
                                   f"本次不重复更新"), dict(prior)
            duplicate = self._find_request(requests, request_id, tracking_no, receipt_kind)
            if duplicate is not None:
                record = self._record_request(
                    entry, tracking_no, receipt_kind, REQUEST_NOT_DONE, source_terminal, request_id,
                    note=f"重复回执，原办理结论为{duplicate.get('办理结论')}，本次未再更新",
                )
                return entry, f"该{receipt_kind}回执已办理过（原结论：{duplicate['办理结论']}），本次不重复更新", record

            current_no = entry.get("当前物流单号", "")
            history: list[dict[str, Any]] = entry["历史物流单号"]
            applied: list[dict[str, Any]] = entry["换单申请"]

            # 已签收后不再受理新的承运变更
            if entry.get("承运状态") == CARRIER_SIGNED:
                record = self._record_request(
                    entry, tracking_no, receipt_kind, REQUEST_NOT_DONE, source_terminal, request_id,
                    note="发运已签收，承运单不再变更",
                )
                self._persist_idempotent(request_id, entry_id, entry, record, "发运已签收，回执未再办理")
                return entry, "发运已签收，承运单不再变更", record

            base_record: dict[str, Any] | None = None
            message = ""

            if receipt_kind == "承运确认":
                if tracking_no == current_no and entry.get("承运状态") == CARRIER_PENDING:
                    # 承运方对当前单的首次确认（含迟到的 W1 确认先于换单到达的情形）
                    entry["承运状态"] = CARRIER_ACTIVE
                    self._stamp_carrier(entry, tracking_no)
                    base_record = self._record_request(
                        entry, tracking_no, receipt_kind, REQUEST_DONE, source_terminal, request_id,
                        note="承运方已受理当前物流单",
                    )
                    message = f"承运方已受理物流单 {tracking_no}"
                else:
                    # 当前单已受理/已换单，重复或迟到的确认不再产生办理
                    note = "当前承运单已受理，重复确认未再办理"
                    conclusion = REQUEST_NOT_DONE
                    if tracking_no != current_no:
                        note = f"当前承运单已切换为 {current_no}，旧单 {tracking_no} 的迟到确认需追回"
                        conclusion = REQUEST_RECOVER
                    base_record = self._record_request(
                        entry, tracking_no, receipt_kind, conclusion, source_terminal, request_id, note=note,
                    )
                    message = note

            else:  # 承运换单
                prior_same_no = any(
                    r.get("物流单号") == tracking_no and r.get("回执类型") == "承运换单"
                    for r in requests
                )
                if tracking_no == current_no:
                    # 换单目标就是当前单：属于重复换单回执，不重复办理
                    conclusion = REQUEST_NOT_DONE if prior_same_no else REQUEST_DONE
                    note = (f"{tracking_no} 已是当前承运单，重复换单回执未再办理"
                            if prior_same_no else f"{tracking_no} 已是当前承运单")
                    base_record = self._record_request(
                        entry, tracking_no, receipt_kind, conclusion,
                        source_terminal, request_id, note=note,
                    )
                    message = f"物流单 {tracking_no} 已是当前承运单，无需重复换单"
                elif any(h.get("物流单号") == tracking_no for h in history):
                    # 退回历史单号的迟到换单：旧单仍可查，但不能重新成为跟进单
                    base_record = self._record_request(
                        entry, tracking_no, receipt_kind, REQUEST_RECOVER, source_terminal, request_id,
                        note=f"单号 {tracking_no} 已是历史单号，不能重新承接，回执待追回",
                    )
                    message = f"物流单 {tracking_no} 已被替换为历史单号，迟到换单回执待追回"
                else:
                    # 真正的换单生效：一次货只保留一张可继续跟进的承运单
                    old_no = current_no
                    history.append({
                        "物流单号": old_no,
                        "承运状态": CARRIER_REPLACED,
                        "原承运状态": entry.get("承运状态", ""),
                        "换单时间": self._now(),
                        "换新单号": tracking_no,
                    })
                    entry["物流单号"] = tracking_no
                    entry["当前物流单号"] = tracking_no
                    entry["承运状态"] = CARRIER_ACTIVE
                    self._stamp_carrier(entry, tracking_no)
                    # 申请清单中同目标的待回执申请同步收口（两台终端同时提交同一换单）
                    for app in applied:
                        if app.get("新物流单号") == tracking_no and app.get("状态") == "待承运方回执":
                            app["状态"] = "已生效"
                            app["收口时间"] = self._now()
                    base_record = self._record_request(
                        entry, tracking_no, receipt_kind, REQUEST_DONE, source_terminal, request_id,
                        note=f"承运单由 {old_no} 换为 {tracking_no}，旧单保留为历史单号",
                        old_no=old_no,
                    )
                    store.log_event(self.MODULE, entry_id, "carrier_replace",
                                    {"from": old_no, "to": tracking_no, "request_id": request_id})
                    message = f"承运换单已生效：{old_no} → {tracking_no}，原出货对象与装车码段保持不变"

            self._persist_idempotent(request_id, entry_id, entry, base_record, message)
            return entry, message, base_record

    def submit_delivery_receipt(
        self,
        entry_id: int,
        tracking_no: str,
        *,
        request_id: str = "",
        source_terminal: str = "",
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """受理一次收货（签收）回执。

        只有当前承运单可以签收；旧单号上的签收记为待追回。签收只更新一次，
        重复签收回执不再产生办理，已收货后可查到实际收到的单号与更正轨迹。
        """
        tracking_no = str(tracking_no or "").strip()
        request_id = str(request_id or "").strip()

        with store.locked():
            if request_id:
                cached = store.check_idempotent(self._idem_key(entry_id, request_id))
                if cached:
                    record = dict(cached["request"])
                    return cached.get("entry"), f"幂等：{cached.get('message', '该回执已办理')}", record

            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档", {}
            if not tracking_no:
                return None, "签收回执缺少物流单号", {}
            if entry.get("status") != "已确认":
                return None, f"{self.ENTITY}尚未确认发运，不能受理签收回执", {}

            self._init_carrier_state(entry)
            requests: list[dict[str, Any]] = entry["承运请求记录"]

            # 归属校验优先：外单单号直接拒绝，只记事件日志、不进本单请求账本
            owner = self.find_shipment_by_tracking(tracking_no)
            if owner is not None and int(owner.get("id", 0)) != entry_id:
                store.log_event(self.MODULE, entry_id, "delivery_request_rejected",
                                {"tracking_no": tracking_no,
                                 "reason": "单号已属于其他发运", "request_id": request_id})
                return None, f"物流单号 {tracking_no} 已属于其他发运，签收不能写入本单", {}
            if owner is None:
                store.log_event(self.MODULE, entry_id, "delivery_request_rejected",
                                {"tracking_no": tracking_no,
                                 "reason": "单号与本票发运无关", "request_id": request_id})
                return None, f"物流单号 {tracking_no} 与本票发运无关，签收不能写入本单", {}

            # 业务幂等：同 request_id 重放不新增留痕；同单号重复签收新增「未办」留痕
            if request_id:
                prior = next((r for r in requests
                              if r.get("request_id") == request_id and r.get("回执类型") == "签收"), None)
                if prior is not None:
                    return entry, (f"该签收回执已办理过（原结论：{prior['办理结论']}），"
                                   f"本次不重复更新"), dict(prior)
            duplicate = self._find_request(requests, request_id, tracking_no, "签收")
            if duplicate is not None:
                return entry, f"该签收回执已办理（结论：{duplicate['办理结论']}），不重复更新", dict(duplicate)

            current_no = entry.get("当前物流单号", "")

            if entry.get("承运状态") == CARRIER_SIGNED:
                # 已收货：同单号重复签收 -> 未办；其他单号（如迟到旧单）-> 待追回
                if tracking_no == entry.get("实际签收单号"):
                    conclusion, note = REQUEST_NOT_DONE, "发运已签收，重复签收回执未再办理"
                else:
                    conclusion = REQUEST_RECOVER
                    note = (f"实际签收单号为 {entry.get('实际签收单号')}，"
                            f"单号 {tracking_no} 的迟到签收需向承运方追回")
                record = self._record_request(
                    entry, tracking_no, "签收", conclusion, source_terminal, request_id, note=note,
                )
                self._persist_idempotent(request_id, entry_id, entry, record, note)
                return entry, note, record

            if tracking_no != current_no:
                note = f"当前承运单为 {current_no}，单号 {tracking_no} 已不是跟进单，签收回执待追回"
                record = self._record_request(
                    entry, tracking_no, "签收", REQUEST_RECOVER, source_terminal, request_id, note=note,
                )
                self._persist_idempotent(request_id, entry_id, entry, record, note)
                return entry, note, record

            # 首次有效签收：落在当前承运单上，只办理一次
            entry["承运状态"] = CARRIER_SIGNED
            entry["实际签收单号"] = tracking_no
            entry["签收时间"] = self._now()
            entry["pending"] = False
            record = self._record_request(
                entry, tracking_no, "签收", REQUEST_DONE, source_terminal, request_id,
                note=f"收货方已凭 {tracking_no} 签收",
            )
            store.log_event(self.MODULE, entry_id, "delivery_signed",
                            {"tracking_no": tracking_no, "request_id": request_id})
            message = f"签收回执已生效，实际收货物流单号：{tracking_no}"
            self._persist_idempotent(request_id, entry_id, entry, record, message)
            return entry, message, record

    # ── 值班员侧：换单申请与旧单可用性 ──

    def apply_carrier_replace(
        self,
        entry_id: int,
        new_tracking_no: str,
        *,
        request_id: str = "",
        source_terminal: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """值班员在发运页提交承运换单申请（货已离库，等待承运方回执）。

        两台终端可同时提交；相同目标单号的并发申请只登记一次，最终以承运方回执为准。
        """
        new_tracking_no = str(new_tracking_no or "").strip()
        request_id = str(request_id or "").strip()
        with store.locked():
            if request_id:
                cached = store.check_idempotent(self._idem_key(entry_id, request_id))
                if cached:
                    return cached.get("entry"), f"幂等：{cached.get('message', '该申请已提交')}"

            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if not new_tracking_no:
                return None, "换单申请缺少新物流单号"
            if entry.get("status") != "已确认":
                return None, "发运尚未确认离库，不能申请承运换单"
            self._init_carrier_state(entry)
            if entry.get("承运状态") == CARRIER_SIGNED:
                return None, "发运已签收，不能再申请换单"

            current_no = entry.get("当前物流单号", "")
            if new_tracking_no == current_no:
                return entry, f"物流单 {new_tracking_no} 已是当前承运单，无需换单"

            # 新单号不得占用其他发运的任何已知单号（一次货一张可跟进承运单）
            owner = self.find_shipment_by_tracking(new_tracking_no)
            if owner is not None and int(owner.get("id", 0)) != entry_id:
                return None, f"物流单号 {new_tracking_no} 已属于发运单 {owner.get('id')}，不能换入本单"
            if any(h.get("物流单号") == new_tracking_no for h in entry["历史物流单号"]):
                return None, f"物流单号 {new_tracking_no} 是本票历史单号，不能重新承接"

            applied: list[dict[str, Any]] = entry["换单申请"]
            for app in applied:
                if app.get("新物流单号") == new_tracking_no and app.get("状态") == "待承运方回执":
                    return entry, f"换单申请 {new_tracking_no} 已在途，等待承运方回执，请勿重复提交"

            applied.append({
                "新物流单号": new_tracking_no,
                "原物流单号": current_no,
                "状态": "待承运方回执",
                "申请时间": self._now(),
                "来源终端": source_terminal,
                "request_id": request_id,
            })
            store.log_event(self.MODULE, entry_id, "carrier_replace_apply",
                            {"from": current_no, "to": new_tracking_no, "request_id": request_id})
            message = f"换单申请已提交（{current_no} → {new_tracking_no}），尚待承运方回执"
            if request_id:
                store.record_idempotent(self._idem_key(entry_id, request_id),
                                        {"entry": dict(entry), "message": message})
            return entry, message

    def old_number_usable(self, entry_id: int, tracking_no: str) -> dict[str, Any]:
        """发运页重新进入时，判断旧物流单是否还能用于继续交接。"""
        with store.locked():
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return {"found": False, "usable": False, "reason": "发运单不存在"}
            self._init_carrier_state(entry)
            current_no = entry.get("当前物流单号", "")
            known = self._all_known_numbers(entry)
            if tracking_no not in known:
                return {"found": False, "usable": False, "reason": f"单号 {tracking_no} 与本票发运无关"}
            usable = tracking_no == current_no and entry.get("承运状态") != CARRIER_SIGNED
            if usable:
                reason = "该单号为当前承运单，可继续交接"
            elif entry.get("承运状态") == CARRIER_SIGNED:
                reason = f"发运已凭 {entry.get('实际签收单号')} 签收，旧单不能继续交接"
            else:
                reason = f"该单号已被 {current_no} 替换为历史单号，不能继续交接，请使用当前承运单"
            return {
                "found": True,
                "usable": usable,
                "tracking_no": tracking_no,
                "current_tracking_no": current_no,
                "carrier_status": entry.get("承运状态"),
                "reason": reason,
            }

    # ── 查询：重新进入核对、请求追踪、按单号反查 ──

    def get_carrier_detail(self, entry_id: int) -> dict[str, Any] | None:
        """发运页重新进入时核对当时实际受理的物流单与完整更正轨迹。"""
        with store.locked():
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None
            self._init_carrier_state(entry)
            return {
                "shipment_id": entry_id,
                "status": entry.get("status"),
                "原始物流单号": entry.get("原始物流单号"),
                "当前物流单号": entry.get("当前物流单号"),
                "物流单号": entry.get("物流单号"),
                "承运状态": entry.get("承运状态"),
                "实际签收单号": entry.get("实际签收单号"),
                "签收时间": entry.get("签收时间"),
                "旧单仍可定位": True,
                "历史物流单号": [dict(h) for h in entry["历史物流单号"]],
                "换单申请": [dict(a) for a in entry["换单申请"]],
                "承运请求记录": [dict(r) for r in entry["承运请求记录"]],
                "关联码段": [
                    {"id": c.get("id"), "登记编号": c.get("登记编号"),
                     "起始码号": c.get("起始码号"), "结束码号": c.get("结束码号")}
                    for c in store.rows("trace_code") if c.get("shipment_id") == entry_id
                ],
            }

    def get_request_status(self, entry_id: int, request_id: str | None = None,
                           tracking_no: str | None = None) -> list[dict[str, Any]]:
        """查询 W1/W2 等每次请求的办理结论：已办 / 未办 / 待追回。"""
        with store.locked():
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return []
            self._init_carrier_state(entry)
            records = entry["承运请求记录"]
            result = records
            if request_id:
                result = [r for r in result if r.get("request_id") == request_id]
            if tracking_no:
                result = [r for r in result if r.get("物流单号") == tracking_no]
            return [dict(r) for r in result]

    def find_shipment_by_tracking(self, tracking_no: str) -> dict[str, Any] | None:
        """旧单号/当前单号都能定位本票发运（一次货始终只有这一张发运单）。"""
        tracking_no = str(tracking_no or "").strip()
        if not tracking_no:
            return None
        with store.locked():
            for row in store.rows(self.MODULE):
                if tracking_no in self._all_known_numbers(row):
                    return row
            return None

    # ── 既有跨模块查询 ──

    def get_shipped_batches(self) -> list[dict[str, Any]]:
        """获取已发运的批次清单。"""
        return [r for r in store.rows(self.MODULE) if r.get("status") == "已确认"]

    def get_trace_codes_for_shipment(self, shipment_entry_id: int) -> list[dict[str, Any]]:
        """获取关联到发运单的溯源码段。"""
        return [r for r in store.rows("trace_code") if r.get("shipment_id") == shipment_entry_id]

    def get_shipment_lineage(self, shipment_entry_id: int) -> list[dict[str, Any]]:
        """获取发运单关联的完整批次追溯链。"""
        entry = store.find(self.MODULE, shipment_entry_id)
        if entry is None:
            return []
        batch_no = entry.get("批次号", "")
        if not batch_no:
            return []
        lineage = store.get_lineage(batch_no)
        result = []
        for node in lineage:
            row = store.find(node["module"], node["entry_id"])
            if row:
                result.append({
                    "module": node["module"],
                    "entry_id": node["entry_id"],
                    "status": row.get("status", ""),
                    "data": dict(row),
                })
        return result

    # ── 内部辅助 ──

    def _init_carrier_state(self, entry: dict[str, Any]) -> None:
        """确认发运后初始化承运受理账本；幂等，不覆盖既有状态。"""
        original = str(entry.get("原始物流单号") or entry.get("物流单号") or "").strip()
        if original:
            entry.setdefault("原始物流单号", original)
        entry.setdefault("当前物流单号", str(entry.get("物流单号") or "").strip())
        entry.setdefault("承运状态", CARRIER_PENDING)
        entry.setdefault("历史物流单号", [])
        entry.setdefault("换单申请", [])
        entry.setdefault("承运请求记录", [])
        entry.setdefault("实际签收单号", "")
        entry.setdefault("签收时间", "")

    def _all_known_numbers(self, entry: dict[str, Any]) -> set[str]:
        """本票发运已知的全部单号：原始/当前 + 历史 + 申请中。"""
        numbers = set()
        for key in ("物流单号", "原始物流单号", "当前物流单号"):
            val = str(entry.get(key) or "").strip()
            if val:
                numbers.add(val)
        for h in entry.get("历史物流单号", []) or []:
            val = str(h.get("物流单号") or "").strip()
            if val:
                numbers.add(val)
        for a in entry.get("换单申请", []) or []:
            val = str(a.get("新物流单号") or "").strip()
            if val:
                numbers.add(val)
        for r in entry.get("承运请求记录", []) or []:
            val = str(r.get("物流单号") or "").strip()
            if val:
                numbers.add(val)
        return numbers

    def _find_request(self, requests: list[dict[str, Any]], request_id: str,
                      tracking_no: str, receipt_kind: str) -> dict[str, Any] | None:
        """查找重复请求。

        带 request_id 时按请求键精确回放；不带 request_id 时，只有此前已真正生效
        （已办）的同单号同类型回执才算重复，迟到/待追回回执不影响后续正常办理。
        """
        for r in requests:
            if request_id and r.get("request_id") == request_id:
                return r
        if not request_id:
            for r in requests:
                if (r.get("物流单号") == tracking_no
                        and r.get("回执类型") == receipt_kind
                        and r.get("办理结论") == REQUEST_DONE):
                    return r
        return None

    def _record_request(self, entry: dict[str, Any], tracking_no: str, receipt_kind: str,
                        conclusion: str, source_terminal: str, request_id: str,
                        note: str, **extra: Any) -> dict[str, Any]:
        record = {
            "物流单号": tracking_no,
            "回执类型": receipt_kind,
            "办理结论": conclusion,
            "来源终端": source_terminal,
            "request_id": request_id,
            "时间": self._now(),
            "备注": note,
        }
        record.update(extra)
        entry["承运请求记录"].append(record)
        store.log_event(self.MODULE, int(entry["id"]), "carrier_request",
                        {"tracking_no": tracking_no, "kind": receipt_kind,
                         "conclusion": conclusion, "request_id": request_id})
        return dict(record)

    def _stamp_carrier(self, entry: dict[str, Any], tracking_no: str) -> None:
        entry["承运受理单号"] = tracking_no
        entry["承运受理时间"] = self._now()

    def _persist_idempotent(self, request_id: str, entry_id: int,
                            entry: dict[str, Any], record: dict[str, Any], message: str) -> None:
        if not request_id:
            return
        store.record_idempotent(self._idem_key(entry_id, request_id), {
            "entry": dict(entry),
            "message": message,
            "request": dict(record),
        })

    def _idem_key(self, entry_id: int, request_id: str) -> str:
        return f"shipment:{entry_id}:{request_id}"

    def _now(self) -> str:
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
