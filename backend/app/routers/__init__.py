"""业务路由汇总：所有模块共用一套资源路由，流水线路由独立注册。"""
from __future__ import annotations

from app.routers import resource, pipeline_routes, shipment_routes

# shipment_routes 含 /api/shipment/by-tracking 等固定路径，须先于通用资源路由注册，
# 否则会被 /api/{module}/{entry_id} 的动态路径抢先匹配。
ROUTERS = [shipment_routes, resource, pipeline_routes]