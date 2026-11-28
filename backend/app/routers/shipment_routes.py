"""发运交接专用路由：承运换单申请、承运回执、签收回执与请求追踪。

与通用资源路由不同，这些接口承载运输回执迟到/并发到达时的恢复一致性，
全部串行化在 ShipmentService 的写锁临界区内，保证一次货只有一张可继续跟进的承运单。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.schemas import (
    CarrierReceiptPayload,
    CarrierReplacePayload,
    DeliveryReceiptPayload,
)
from app.services.shipment import ShipmentService

router = APIRouter(prefix="/api/shipment", tags=["发运承运回执"])


def _service() -> ShipmentService:
    from app.services import service_for
    return service_for("shipment")  # type: ignore[return-value]


@router.get("/by-tracking/{tracking_no}")
def find_by_tracking(tracking_no: str) -> dict[str, Any]:
    """旧单号/当前单号都能定位本票发运。"""
    entry = _service().find_shipment_by_tracking(tracking_no)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"物流单号 {tracking_no} 未关联任何发运单")
    return {"ok": True, "entry": entry}


@router.get("/{entry_id}/carrier")
def carrier_detail(entry_id: int) -> dict[str, Any]:
    """重新进入发运页：核对当时实际受理的物流单、历史单号与码段。"""
    detail = _service().get_carrier_detail(entry_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"发运单 {entry_id} 不存在或已归档")
    return {"ok": True, "detail": detail}


@router.get("/{entry_id}/old-number-usable")
def old_number_usable(
    entry_id: int,
    tracking_no: str = Query(..., description="待核对的旧物流单号"),
) -> dict[str, Any]:
    """尚待承运方回执时，发运页显示旧单是否还能继续交接。"""
    result = _service().old_number_usable(entry_id, tracking_no)
    if not result.get("found"):
        raise HTTPException(status_code=404, detail=result.get("reason", "单号无法定位发运单"))
    return {"ok": True, "detail": result}


@router.post("/{entry_id}/replace-apply")
def apply_replace(entry_id: int, payload: CarrierReplacePayload) -> dict[str, Any]:
    """值班员从发运页提交承运换单申请（两台终端可同时到达）。"""
    entry, message = _service().apply_carrier_replace(
        entry_id,
        payload.new_tracking_no,
        request_id=payload.request_id or "",
        source_terminal=payload.source_terminal or "",
    )
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry}


@router.post("/{entry_id}/carrier-receipt")
def carrier_receipt(entry_id: int, payload: CarrierReceiptPayload) -> dict[str, Any]:
    """承运方响应写入：承运确认或承运换单回执（迟到/重复均幂等）。"""
    entry, message, record = _service().submit_carrier_receipt(
        entry_id,
        payload.tracking_no,
        payload.receipt_kind,
        request_id=payload.request_id or "",
        source_terminal=payload.source_terminal or "",
    )
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry, "request": record}


@router.post("/{entry_id}/delivery-receipt")
def delivery_receipt(entry_id: int, payload: DeliveryReceiptPayload) -> dict[str, Any]:
    """收货签收回执：只能落在当前承运单，旧单迟到签收记为待追回。"""
    entry, message, record = _service().submit_delivery_receipt(
        entry_id,
        payload.tracking_no,
        request_id=payload.request_id or "",
        source_terminal=payload.source_terminal or "",
    )
    if entry is None:
        raise HTTPException(status_code=400, detail=message)
    return {"ok": True, "message": message, "entry": entry, "request": record}


@router.get("/{entry_id}/requests")
def request_status(
    entry_id: int,
    request_id: str | None = Query(default=None),
    tracking_no: str | None = Query(default=None),
) -> dict[str, Any]:
    """查询每次 W1/W2 请求的办理结论：已办 / 未办 / 待追回。"""
    records = _service().get_request_status(
        entry_id, request_id=request_id, tracking_no=tracking_no)
    return {"ok": True, "requests": records}
