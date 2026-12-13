"""Device tracker for the Yadea integration.

雅迪云端没有实时定位接口：车辆休眠时不上报坐标，`bikeRealStatus/getVehRealStatus`
在非骑行状态返回空。因此这里给出的是**最近一次骑行结束时的停车位置**——
取最近一段轨迹的最后一个 GPS 点（骑行中随轨迹刷新，静止时即停车点）。

坐标说明（重要）：
    云端轨迹返回的是 **GCJ-02（火星坐标）**，与高德/腾讯地图一致；
    而 Home Assistant 的地图、zone（区域围栏）、手机定位都用 **WGS-84**，
    同一地点在国内两者相差约 300~600 米。
    因此本实体**对外发布 WGS-84**（`latitude` / `longitude`），用户的
    zone.home 围栏判断才能对齐；原始 GCJ-02 保留在属性里，并声明
    `coordinate_system: "WGS-84"` —— 这样「零跑地图卡」在 auto 模式下
    会把它换回 GCJ-02 再画，车标落在高德底图的正确位置。

轨迹按账号归属：共享账号查不到轨迹，本实体也不会有状态。
"""
from __future__ import annotations

import logging
import math
from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_HOME, STATE_NOT_HOME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util.location import distance

from .const import DOMAIN
from .coordinator import YadeaCoordinator

LOGGER = logging.getLogger(__package__)


# ── 坐标系换算 GCJ-02 → WGS-84 ──────────────────────────────────────
# 算法即国测局公开的 GCJ-02 偏移公式（克拉索夫斯基椭球）；逆变换（GCJ→WGS）
# 没有解析解，用「减一次偏移 + 再迭代一次」的近似法，收敛到亚米级，
# 对「进/出区域围栏」完全够用。
# ⚠️ GCJ-02 有**两个**多项式：纬度用 `_transform_lat`、经度用 `_transform_lon`，
#    经度绝不能借用纬度公式，否则整体偏东数百米（零跑项目踩过的坑）。
_A_GCJ = 6378245.0                     # 克拉索夫斯基椭球长半轴
_EE_GCJ = 0.00669342162296594323       # 第一偏心率平方


def _out_of_china(lat: float, lon: float) -> bool:
    """国境之外不做偏移（GCJ-02 只在中国大陆生效）。"""
    return not (73.66 < lon < 135.05 and 3.86 < lat < 53.55)


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def _delta(lat: float, lon: float) -> tuple[float, float]:
    d_lat = _transform_lat(lon - 105.0, lat - 35.0)
    d_lon = _transform_lon(lon - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1 - _EE_GCJ * magic * magic
    sqrt_magic = math.sqrt(magic)
    d_lat = (d_lat * 180.0) / ((_A_GCJ * (1 - _EE_GCJ)) / (magic * sqrt_magic) * math.pi)
    d_lon = (d_lon * 180.0) / (_A_GCJ / sqrt_magic * math.cos(rad_lat) * math.pi)
    return d_lat, d_lon


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """GCJ-02 → WGS-84（云端轨迹坐标 → HA 地图/区域用的坐标）。"""
    if _out_of_china(lat, lon):
        return lat, lon
    d_lat, d_lon = _delta(lat, lon)
    w_lat, w_lon = lat - d_lat, lon - d_lon
    # 迭代一次：用换算结果再算一遍偏移，误差收敛到 <1 m
    d_lat2, d_lon2 = _delta(w_lat, w_lon)
    return lat - d_lat2, lon - d_lon2


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one tracker per bound vehicle."""
    coordinator: YadeaCoordinator = entry.runtime_data
    bikes = (coordinator.data or {}).get("bikes", [])
    async_add_entities(YadeaLastLocationTracker(coordinator, bike) for bike in bikes)


class YadeaLastLocationTracker(CoordinatorEntity[YadeaCoordinator], TrackerEntity):
    """最近一次骑行的停车位置（非实时定位）。"""

    _attr_has_entity_name = True
    _attr_translation_key = "last_location"
    _attr_icon = "mdi:map-marker-radius"
    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator: YadeaCoordinator, bike: dict) -> None:
        super().__init__(coordinator)
        self.vin = str(bike.get("vin"))
        self._bike = bike
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{self.vin}_last_location"
        self._attr_entity_picture_url = bike.get("imgUrl") or None

    # ---------- 基础信息 ----------

    @property
    def _current(self) -> dict:
        for bike in (self.coordinator.data or {}).get("bikes", []):
            if str(bike.get("vin")) == self.vin:
                return bike
        return self._bike

    @property
    def _location(self) -> dict[str, Any]:
        extras = (self.coordinator.data or {}).get("extras", {}).get(self.vin, {})
        return (extras.get("track") or {}).get("location") or {}

    @property
    def _xy(self) -> tuple[float, float, float, float] | None:
        """(云端 GCJ 纬度, 云端 GCJ 经度, WGS 纬度, WGS 经度)，算一次复用。"""
        loc = self._location
        if not loc:
            return None
        lat, lon = loc.get("latitude"), loc.get("longitude")
        if lat is None or lon is None:
            return None
        g_lat, g_lon = float(lat), float(lon)          # 云端原始: GCJ-02
        w_lat, w_lon = gcj02_to_wgs84(g_lat, g_lon)     # 对外发布: WGS-84
        return g_lat, g_lon, w_lat, w_lon

    @property
    def device_info(self) -> DeviceInfo:
        bike = self._current
        return DeviceInfo(
            identifiers={(DOMAIN, self.vin)},
            name=bike.get("bikeNickName") or bike.get("modelName") or f"Yadea {self.vin}",
            manufacturer="Yadea 雅迪",
            model=bike.get("modelName"),
            serial_number=self.vin,
        )

    @property
    def available(self) -> bool:
        return bool(self._location) and any(
            str(b.get("vin")) == self.vin
            for b in (self.coordinator.data or {}).get("bikes", [])
        )

    # ---------- 位置 ----------

    @property
    def latitude(self) -> float | None:
        """纬度, WGS-84（HA 地图 / zone / 手机口径）。"""
        xy = self._xy
        return xy[2] if xy else None

    @property
    def longitude(self) -> float | None:
        """经度, WGS-84（HA 地图 / zone / 手机口径）。"""
        xy = self._xy
        return xy[3] if xy else None

    @property
    def location_accuracy(self) -> int:
        """云端轨迹点没有精度信息，给 0 表示未知（地图不做精度圈）。"""
        return 0

    @property
    def state(self) -> str | None:
        """在家 / 不在家：按 zone.home 半径判断（location_name 在 2026.11 已废弃）。

        `latitude`/`longitude` 已是 WGS-84，与 zone.home 口径一致，
        围栏判断不会再因 GCJ-02 偏移而误判。
        """
        loc = self._location
        if not loc or self.latitude is None or self.longitude is None:
            return None
        home = self.hass.states.get("zone.home")
        if home is None:
            return STATE_NOT_HOME
        try:
            home_lat = float(home.attributes["latitude"])
            home_lon = float(home.attributes["longitude"])
            radius = float(home.attributes.get("radius") or 100)
        except (KeyError, TypeError, ValueError):
            return STATE_NOT_HOME
        try:
            dist = distance(self.latitude, self.longitude, home_lat, home_lon)
        except ValueError:
            return STATE_NOT_HOME
        return STATE_HOME if dist <= radius else STATE_NOT_HOME

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        loc = self._location
        xy = self._xy
        if not loc or xy is None:
            return {}
        g_lat, g_lon, _, _ = xy
        return {
            "address": loc.get("address"),
            "location_time": loc.get("time"),
            "ride_id": loc.get("ride_id"),
            # 本实体发布的是 WGS-84; 云端原始值(GCJ-02)一并给出, 便于排查
            "coordinate_system": "WGS-84",
            "latitude_gcj": g_lat,
            "longitude_gcj": g_lon,
            # ha_gaode 生态的兼容约定: 服务端见到实体带 gcj02_* 属性就跳过自己的
            # WGS→GCJ 转换、直接用 —— 这里正好是云端原始(GCJ-02), 显示正确。
            "gcj02_latitude": g_lat,
            "gcj02_longitude": g_lon,
            "note": "云端无实时定位，此处为最近一次骑行结束时的停车位置",
        }

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
