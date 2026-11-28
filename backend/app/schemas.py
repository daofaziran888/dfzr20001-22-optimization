"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None


class CarrierReceiptPayload(BaseModel):
    """承运方回执（承运确认/承运换单）。"""
    tracking_no: str
    receipt_kind: str = Field(description="承运确认 或 承运换单")
    request_id: str | None = None
    source_terminal: str | None = None


class DeliveryReceiptPayload(BaseModel):
    """收货方签收回执。"""
    tracking_no: str
    request_id: str | None = None
    source_terminal: str | None = None


class CarrierReplacePayload(BaseModel):
    """值班员发起的承运换单申请。"""
    new_tracking_no: str
    request_id: str | None = None
    source_terminal: str | None = None
