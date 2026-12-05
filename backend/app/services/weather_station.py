"""气象站监测领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

除通用骨架外，还登记气象站的覆盖区域与传感器故障窗口，
供火险等级评定校验测报的有效范围与有效时段。
"""
from __future__ import annotations

from datetime import datetime

from app.services.base import BaseModuleService
from app.store import store


def parse_time(value: object) -> datetime | None:
    """把「YYYY-MM-DD HH:MM」或「YYYY-MM-DD HH:MM:SS」文本解析为时间。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


class WeatherStationService(BaseModuleService):
    MODULE = "weather_station"
    ENTITY = "气象数据"
    OPERATION_TERM = "采集数据"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "监测站点", "覆盖区域", "气温", "风速", "风向", "相对湿度", "降水量",
        "监测时间", "故障开始", "故障结束", "备注说明",
    ]
    REQUIRED_FIELDS = ["监测站点", "气温", "风速"]
    STATUS_ORDER = ["已采集", "数据正常", "传感器故障", "已修复"]
    ACTION_RULES = {"采集数据": "数据正常", "记录正常": "传感器故障", "故障报修": "已修复", "修复确认": "已采集"}
    NEGATIVE_ACTIONS = []

    @staticmethod
    def fault_windows() -> list[dict]:
        """返回气象站已确认的传感器故障窗口。"""
        windows: list[dict] = []
        for row in store.rows("weather_station"):
            if row.get("status") != "传感器故障":
                continue
            start = parse_time(row.get("故障开始"))
            end = parse_time(row.get("故障结束"))
            if start is None or end is None:
                continue
            windows.append({
                "id": row.get("id"),
                "监测站点": row.get("监测站点", ""),
                "覆盖区域": row.get("覆盖区域", ""),
                "故障开始": start,
                "故障结束": end,
            })
        return windows

    @staticmethod
    def in_fault_window(site_name: object, observed_at: datetime | None) -> dict | None:
        """判断某站点的观测时间是否落在任一已确认故障窗口内，命中则返回该窗口。"""
        if observed_at is None:
            return None
        site_text = str(site_name or "").strip()
        for window in WeatherStationService.fault_windows():
            if site_text and window["监测站点"] != site_text:
                continue
            if window["故障开始"] <= observed_at <= window["故障结束"]:
                return window
        return None
