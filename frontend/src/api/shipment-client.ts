/** 发运承运回执 API：换单申请、承运确认/换单回执、签收回执与请求追踪。 */
import { request } from './client'

const API = '/api/shipment'

export type RequestConclusion = '已办' | '未办' | '待追回'

export interface CarrierRequestRecord {
  物流单号: string
  回执类型: string
  办理结论: RequestConclusion
  来源终端: string
  request_id: string
  时间: string
  备注: string
}

export interface CarrierDetail {
  shipment_id: number
  status: string
  原始物流单号: string
  当前物流单号: string
  物流单号: string
  承运状态: string
  实际签收单号: string
  签收时间: string
  旧单仍可定位: boolean
  历史物流单号: { 物流单号: string; 承运状态: string; 换单时间: string; 换新单号: string }[]
  换单申请: { 新物流单号: string; 原物流单号: string; 状态: string; 申请时间: string; 来源终端: string }[]
  承运请求记录: CarrierRequestRecord[]
  关联码段: { id: number; 登记编号: string; 起始码号: string; 结束码号: string }[]
}

export interface OldNumberUsable {
  found: boolean
  usable: boolean
  tracking_no: string
  current_tracking_no: string
  carrier_status: string
  reason: string
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail || `接口返回 ${response.status}`)
  }
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) {
    const detail = (await response.json().catch(() => ({}))) as { detail?: string }
    throw new Error(detail.detail || `接口返回 ${response.status}`)
  }
  return (await response.json()) as T
}

/** 生成一次办理的幂等请求号（同一终端重试时保持一致由调用方决定）。 */
export function newRequestId(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`
}

export async function fetchCarrierDetail(shipmentId: number): Promise<CarrierDetail> {
  const data = await getJson<{ ok: boolean; detail: CarrierDetail }>(`${API}/${shipmentId}/carrier`)
  return data.detail
}

export async function findShipmentByTracking(trackingNo: string): Promise<Record<string, unknown>> {
  const data = await getJson<{ ok: boolean; entry: Record<string, unknown> }>(
    `${API}/by-tracking/${encodeURIComponent(trackingNo)}`,
  )
  return data.entry
}

export async function checkOldNumberUsable(
  shipmentId: number,
  trackingNo: string,
): Promise<OldNumberUsable> {
  const data = await getJson<{ ok: boolean; detail: OldNumberUsable }>(
    `${API}/${shipmentId}/old-number-usable?tracking_no=${encodeURIComponent(trackingNo)}`,
  )
  return data.detail
}

export async function applyCarrierReplace(
  shipmentId: number,
  newTrackingNo: string,
  sourceTerminal: string,
): Promise<{ ok: boolean; message: string }> {
  return postJson(`${API}/${shipmentId}/replace-apply`, {
    new_tracking_no: newTrackingNo,
    request_id: newRequestId('apply'),
    source_terminal: sourceTerminal,
  })
}

export async function submitCarrierReceipt(
  shipmentId: number,
  trackingNo: string,
  receiptKind: '承运确认' | '承运换单',
  sourceTerminal: string,
): Promise<{ ok: boolean; message: string; request: CarrierRequestRecord }> {
  return postJson(`${API}/${shipmentId}/carrier-receipt`, {
    tracking_no: trackingNo,
    receipt_kind: receiptKind,
    request_id: newRequestId('carrier'),
    source_terminal: sourceTerminal,
  })
}

export async function submitDeliveryReceipt(
  shipmentId: number,
  trackingNo: string,
  sourceTerminal: string,
): Promise<{ ok: boolean; message: string; request: CarrierRequestRecord }> {
  return postJson(`${API}/${shipmentId}/delivery-receipt`, {
    tracking_no: trackingNo,
    request_id: newRequestId('delivery'),
    source_terminal: sourceTerminal,
  })
}

export async function fetchRequestStatus(
  shipmentId: number,
  trackingNo?: string,
): Promise<CarrierRequestRecord[]> {
  const query = trackingNo ? `?tracking_no=${encodeURIComponent(trackingNo)}` : ''
  const data = await getJson<{ ok: boolean; requests: CarrierRequestRecord[] }>(
    `${API}/${shipmentId}/requests${query}`,
  )
  return data.requests
}
