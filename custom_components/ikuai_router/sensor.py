"""iKuai Router 传感器平台。"""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Final

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import CONF_ENABLE_CLIENTS, CONF_TRACKERS, LOGGER
from .coordinator import IkuaiCoordinator, normalize_mac
from .entity import (
    IkuaiEntity,
    clients_device,
    compact,
    dig,
    extension_device,
    interfaces_device,
    main_device,
    maintenance_device,
    security_device,
    system,
)


def _rows(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    """从 V4 端点结果里取记录列表。

    不同固件/端点的外壳 key 不统一（data / list / proto3_day / client_list …），
    依次尝试常见 key，最后兜底取第一个 list 值。
    """
    raw = data.get(key) if isinstance(data, dict) else None
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    if isinstance(raw, dict):
        for name in ("data", "list", "rows", "items", "client_data", "proto3_day"):
            val = raw.get(name)
            if isinstance(val, list):
                return [r for r in val if isinstance(r, dict)]
        # 兜底：取第一个值是 list 的字段（如 proto3_day / client_list）
        for val in raw.values():
            if isinstance(val, list) and val and isinstance(val[0], dict):
                return [r for r in val if isinstance(r, dict)]
    return []


def _app_flow_top(data: dict[str, Any]) -> Any:
    """应用流量 TOP1 的应用名；属性里给 TOP10 明细。"""
    rows = _rows(data, "app_flow")
    if not rows:
        return None
    ranked = sorted(
        rows,
        key=lambda r: float(r.get("total") or r.get("download") or 0),
        reverse=True,
    )
    return ranked[0].get("appname") or ranked[0].get("name")


def _app_flow_attrs(data: dict[str, Any]) -> dict[str, Any]:
    rows = _rows(data, "app_flow")
    if not rows:
        return {}
    ranked = sorted(
        rows,
        key=lambda r: float(r.get("total") or r.get("download") or 0),
        reverse=True,
    )[:10]
    top: dict[str, Any] = {}
    for row in ranked:
        name = row.get("appname") or row.get("name")
        if name and name not in top:
            top[name] = {
                "total_bytes": row.get("total"),
                "down_bytes": row.get("total_down"),
                "up_bytes": row.get("total_up"),
            }
    return {"top_apps": top} if top else {}


def _terminal_type_count(data: dict[str, Any]) -> Any:
    """终端类型数量；属性里给各类型终端数与今日流量。"""
    rows = _rows(data, "terminal_stats")
    return len(rows) if rows else None


def _terminal_attrs(data: dict[str, Any]) -> dict[str, Any]:
    rows = _rows(data, "terminal_stats")
    if not rows:
        return {}
    by_type: dict[str, int] = {}
    today_total = 0
    for row in rows:
        kind = str(row.get("client_type") or row.get("device_type") or "未知")
        by_type[kind] = by_type.get(kind, 0) + 1
        try:
            today_total += float(row.get("today_total") or 0)
        except (TypeError, ValueError):
            pass
    return compact(
        {
            "terminal_total": len(rows),
            "by_type": by_type,
            "today_total_bytes": int(today_total) if today_total else None,
        }
    )


def _dhcp6_count(data: dict[str, Any]) -> Any:
    """IPv6 租约数：接口有响应但列表为空 = 0 条；完全无响应才 unknown。"""
    raw = data.get("dhcp6") if isinstance(data, dict) else None
    if not isinstance(raw, dict) or not raw:
        # 老固件/令牌档根本没这个端点，才降级为 unknown
        return None
    for key in ("total", "client_total", "lease_total"):
        total = raw.get(key)
        if total is not None:
            try:
                return int(total)
            except (TypeError, ValueError):
                pass
    rows = _rows(data, "dhcp6")
    # 接口正常返回（哪怕空列表）就报具体条数，别让"没开 IPv6"显示成 unknown
    return len(rows)


def _speedtest_field(data: dict[str, Any], field: str) -> Any:
    """最近测速：取第一个有结果的 WAN 口的指定字段（Kbps → Mbps）。"""
    rows = dig(data, "speedtest", "data") or {}
    for row in rows.values():
        if isinstance(row, dict) and row.get(field) not in (None, ""):
            try:
                return round(float(row[field]) / 1000, 2)
            except (TypeError, ValueError):
                return None
    return None


def _speedtest_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """测速详情：任务状态 + 各 WAN 口的上/下行（Mbps）。"""
    spd = dig(data, "speedtest") or {}
    per_wan: dict[str, Any] = {}
    for name, row in (spd.get("data") or {}).items():
        if not isinstance(row, dict):
            continue
        try:
            per_wan[name] = {
                "download_mbps": round(float(row["download"]) / 1000, 2),
                "upload_mbps": round(float(row["upload"]) / 1000, 2),
            }
        except (KeyError, TypeError, ValueError):
            per_wan[name] = {"status": row.get("status_msg")}
    return compact(
        {
            "status": spd.get("global_status_msg"),
            "interfaces": ",".join((spd.get("data") or {}).keys()) or None,
            "per_wan": per_wan or None,
        }
    )


@dataclass(frozen=True, kw_only=True)
class IkuaiSensorDescription(SensorEntityDescription):
    """带取值函数的描述符。"""

    value_fn: Callable[[dict[str, Any]], Any] = lambda _: None
    attr_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _short_version(value: Any) -> Any:
    if not value:
        return None
    match = re.search(r"\d+(?:\.\d+){1,3}", str(value))
    return match.group(0) if match else str(value)


def _format_duration(seconds: Any) -> str | None:
    """秒数格式化：≥1 天显示「X天 X小时」，不足 1 天显示「X小时」，不足 1 小时显示「X分钟」。"""
    try:
        total = int(float(seconds))
    except (TypeError, ValueError):
        return None
    if total < 0:
        return None
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}天 {hours}小时"
    if hours:
        return f"{hours}小时"
    return f"{minutes}分钟"


def _overview_attrs(d: dict[str, Any]) -> dict[str, Any]:
    """路由器概况聚合卡：一张卡看全貌，方便仪表盘直接引用。"""
    system = d.get("system", {})
    traffic = d.get("traffic", {})
    backup = d.get("backup", {})
    attrs: dict[str, Any] = {
        "固件": system.get("ver_string"),
        "运行时长_秒": system.get("uptime"),
        "CPU 使用率": system.get("cpu_load"),
        "内存": system.get("memory_detail"),
        "日志分区": system.get("log_disk"),
        "WAN IP": system.get("wan_ip_list"),
        "连接数": system.get("connect_detail"),
        "在线终端明细": system.get("online_user_detail"),
        "无线": system.get("wireless_detail") or None,
        "DHCP 静态绑定数": d.get("dhcp", {}).get("total"),
        "今日流量_MB": traffic.get("total_mb"),
        "流量排行第一": {"name": traffic.get("top_name"), "MB": traffic.get("top_mb")}
        if traffic.get("top_name")
        else None,
        "最新备份": {"file": backup.get("filename"), "时间戳": backup.get("timestamp")}
        if backup
        else None,
        "接口": list(d.get("interfaces", {}).keys()),
    }
    return {k: v for k, v in attrs.items() if v is not None}


SYSTEM_SENSORS: Final = (
    IkuaiSensorDescription(
        key="cpu_load",
        translation_key="cpu_load",
        icon="mdi:cpu-64-bit",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d: system(d).get("cpu_load"),
        attr_fn=lambda d: compact(
            {"cores": system(d).get("cpu_cores"), "freq": system(d).get("freq")}
        ),
    ),
    IkuaiSensorDescription(
        key="memory_usage",
        translation_key="memory_usage",
        icon="mdi:memory",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda d: system(d).get("memory_usage"),
        attr_fn=lambda d: system(d).get("memory_detail"),
    ),
    IkuaiSensorDescription(
        key="uptime",
        translation_key="uptime",
        icon="mdi:clock-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _format_duration(system(d).get("uptime")),
    ),
    IkuaiSensorDescription(
        key="temperature",
        translation_key="temperature",
        icon="mdi:thermometer",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: system(d).get("temperature"),
    ),
    IkuaiSensorDescription(
        key="online_users",
        translation_key="online_users",
        icon="mdi:account-multiple",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: system(d).get("online_users"),
        attr_fn=lambda d: system(d).get("online_user_detail"),
    ),
    IkuaiSensorDescription(
        key="connection_count",
        translation_key="connection_count",
        icon="mdi:lan-connect",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="个",
        value_fn=lambda d: system(d).get("connection_count"),
        attr_fn=lambda d: system(d).get("connect_detail"),
    ),
    IkuaiSensorDescription(
        key="upload_speed",
        translation_key="upload_speed",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: system(d).get("upload"),
        attr_fn=lambda d: compact(
            {"ipv6_upload_speed_mb": dig(d, "system", "v6_stats", "upload_speed")}
        ),
    ),
    IkuaiSensorDescription(
        key="download_speed",
        translation_key="download_speed",
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: system(d).get("download"),
        attr_fn=lambda d: compact(
            {"ipv6_download_speed_mb": dig(d, "system", "v6_stats", "download_speed")}
        ),
    ),
    IkuaiSensorDescription(
        key="total_upload",
        translation_key="total_upload",
        icon="mdi:upload-lock",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: system(d).get("total_up"),
    ),
    IkuaiSensorDescription(
        key="total_download",
        translation_key="total_download",
        icon="mdi:download-lock",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: system(d).get("total_down"),
    ),
    IkuaiSensorDescription(
        key="wan_ip",
        translation_key="wan_ip",
        icon="mdi:ip-network-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: system(d).get("wan_ip"),
        attr_fn=lambda d: {
            "all_wan_ips": system(d).get("wan_ip_list"),
            "wan_online": f"{d['wan']['online']}/{d['wan']['total']}",
        },
    ),
    IkuaiSensorDescription(
        key="overview",
        translation_key="overview",
        icon="mdi:router-network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: system(d).get("online_users"),
        attr_fn=_overview_attrs,
    ),
)

WIRELESS_SENSORS: Final = (
    IkuaiSensorDescription(
        key="ap_online",
        translation_key="ap_online",
        icon="mdi:access-point",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: system(d).get("ap_online"),
        attr_fn=lambda d: system(d).get("wireless_detail"),
    ),
)

# 密码档 V4 扩展：全局连接/流量（lan/stream）、告警、测速。
# 老固件/令牌档无数据 → value_fn 返回 None，实体为 unknown，不创建也没有损失。
GLOBAL_SENSORS: Final = (
    IkuaiSensorDescription(
        key="global_connections",
        translation_key="global_connections",
        icon="mdi:lan-connect",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: (d.get("global_stream") or {}).get("connect_num"),
    ),
    IkuaiSensorDescription(
        key="global_download",
        translation_key="global_download",
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        # iKuai stream 的 upload/download 原始单位是 B/s；显示层换算成 KB/s
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: (d.get("global_stream") or {}).get("download"),
    ),
    IkuaiSensorDescription(
        key="global_upload",
        translation_key="global_upload",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: (d.get("global_stream") or {}).get("upload"),
    ),
    IkuaiSensorDescription(
        key="global_total_down",
        translation_key="global_total_down",
        icon="mdi:download-outline",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        # 累计流量按字节透传，显示层换算成 GB
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d: (d.get("global_stream") or {}).get("total_down"),
    ),
    IkuaiSensorDescription(
        key="global_total_up",
        translation_key="global_total_up",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d: (d.get("global_stream") or {}).get("total_up"),
    ),
    IkuaiSensorDescription(
        key="warnings",
        translation_key="warnings",
        icon="mdi:shield-alert-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: (d.get("warnings") or {}).get("total"),
        attr_fn=lambda d: compact(d.get("warnings") or {}),
    ),
    IkuaiSensorDescription(
        key="speedtest_download",
        translation_key="speedtest_download",
        icon="mdi:speedometer",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.MEGABITS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=lambda d: _speedtest_field(d, "download"),
        attr_fn=_speedtest_attrs,
    ),
    # 第一梯队：应用流量 TOP / 终端类型统计 / IPv6 租约数
    IkuaiSensorDescription(
        key="app_flow_top",
        translation_key="app_flow_top",
        icon="mdi:chart-line",
        value_fn=_app_flow_top,
        attr_fn=_app_flow_attrs,
    ),
    IkuaiSensorDescription(
        key="terminal_types",
        translation_key="terminal_types",
        icon="mdi:devices",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_terminal_type_count,
        attr_fn=_terminal_attrs,
    ),
    IkuaiSensorDescription(
        key="dhcp6_leases",
        translation_key="dhcp6_leases",
        icon="mdi:ip-network-outline",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_dhcp6_count,
    ),
)

NETWORK_SENSORS: Final = (
    IkuaiSensorDescription(
        key="dhcp_static",
        translation_key="dhcp_static",
        icon="mdi:ip-network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=lambda d: d["dhcp"]["total"],
        attr_fn=lambda d: {"bindings": d["dhcp"]["items"][:50]},
    ),
    IkuaiSensorDescription(
        key="traffic_today",
        translation_key="traffic_today",
        icon="mdi:chart-bar",
        native_unit_of_measurement=UnitOfInformation.MEGABYTES,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=1,
        value_fn=lambda d: d["traffic"]["total_mb"],
        attr_fn=lambda d: {
            "clients": d["traffic"]["client_count"],
            "top_talker": d["traffic"]["top_name"],
            "ranking": d["traffic"]["ranking"],
        },
    ),
)

MAINTENANCE_SENSORS: Final = (
    IkuaiSensorDescription(
        key="firmware_version",
        translation_key="firmware_version",
        icon="mdi:chip",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: _short_version(dig(d, "system", "verinfo", "version"))
        or _short_version(system(d).get("ver_string")),
        attr_fn=lambda d: dict(system(d).get("verinfo") or {}),
    ),
    IkuaiSensorDescription(
        key="upgrade_status",
        translation_key="upgrade_status",
        icon="mdi:update",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["maintenance"]["state"],
        attr_fn=lambda d: d["maintenance"]["detail"],
    ),
    IkuaiSensorDescription(
        key="latest_backup",
        translation_key="latest_backup",
        icon="mdi:database-check",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d["backup"].get("filename"),
        attr_fn=lambda d: {k: v for k, v in d["backup"].items() if k != "filename"},
    ),
)

INTERFACE_SENSORS: Final = (
    IkuaiSensorDescription(
        key="upload",
        translation_key="iface_upload",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="download",
        translation_key="iface_download",
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="total_up",
        translation_key="iface_total_up",
        icon="mdi:upload",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    IkuaiSensorDescription(
        key="total_down",
        translation_key="iface_total_down",
        icon="mdi:download",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        suggested_display_precision=2,
        state_class=SensorStateClass.TOTAL_INCREASING,
    ),
    IkuaiSensorDescription(
        key="conn",
        translation_key="iface_conn",
        icon="mdi:lan-connect",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="个",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    IkuaiSensorDescription(
        key="ip",
        translation_key="iface_ip",
        icon="mdi:ip-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

# 仅 WAN 线路创建
WAN_EXTRA_SENSORS: Final = (
    IkuaiSensorDescription(
        key="wan_uptime",
        translation_key="iface_wan_uptime",
        icon="mdi:timer-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

WAN_V6_SENSORS: Final = (
    IkuaiSensorDescription(
        key="v6_upload",
        translation_key="wan_v6_upload",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="v6_download",
        translation_key="wan_v6_download",
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="v6_conn",
        translation_key="wan_v6_conn",
        icon="mdi:ip-network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="个",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)

DISK_SENSORS: Final = (
    IkuaiSensorDescription(
        key="total",
        translation_key="disk_total",
        icon="mdi:harddisk",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="used",
        translation_key="disk_used",
        icon="mdi:database",
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="usage",
        translation_key="disk_usage",
        icon="mdi:chart-arc",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

CLIENT_SENSORS: Final = (
    IkuaiSensorDescription(
        key="download",
        translation_key="client_download",
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    IkuaiSensorDescription(
        key="upload",
        translation_key="client_upload",
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.MEGABYTES_PER_SECOND,
        suggested_display_precision=2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: IkuaiCoordinator = entry.runtime_data
    data = coordinator.data or {}
    entities: list[SensorEntity] = []

    for desc in SYSTEM_SENSORS:
        # 软路由通常没有温度探头，没值就不创建实体，避免长期 unknown
        if desc.key == "temperature" and data.get("system", {}).get("temperature") is None:
            continue
        entities.append(IkuaiSystemSensor(coordinator, desc))

    if coordinator.wifi_supported:
        for desc in WIRELESS_SENSORS:
            entities.append(IkuaiSystemSensor(coordinator, desc))

    for desc in NETWORK_SENSORS:
        entities.append(IkuaiNetworkSensor(coordinator, desc))

    # 密码档 V4 扩展：全局流量/告警/测速（老固件无数据 → value 为 None，安全 unknown）
    for desc in GLOBAL_SENSORS:
        if desc.key == "warnings":
            entities.append(IkuaiNetworkSensor(coordinator, desc))
        elif desc.key in ("speedtest_download", "app_flow_top", "terminal_types", "dhcp6_leases"):
            entities.append(IkuaiExtensionSensor(coordinator, desc))
        else:
            entities.append(IkuaiSystemSensor(coordinator, desc))

    for desc in MAINTENANCE_SENSORS:
        entities.append(IkuaiMaintenanceSensor(coordinator, desc))

    # 接口相关
    interfaces = data.get("interfaces", {})
    # 已配置的 WAN 口（iface_check 里存在的）全部默认启用：
    # wan2 配置了就亮，没配置就不创建；断线只是状态变化，不影响启用
    configured_wans = set(data.get("configured_wans") or ())
    wan_names = sorted(n for n, v in interfaces.items() if v.get("is_wan"))
    first_wan = wan_names[0] if wan_names else None
    lan_names = sorted(n for n in interfaces if n.startswith("lan"))
    default_on = configured_wans | ({lan_names[0]} if lan_names else set())

    for name, iface in interfaces.items():
        if iface.get("is_wan") and name not in configured_wans and name != first_wan:
            # 只在实时流里冒出来、配置里没有的 WAN 口：跳过，不建实体
            continue
        for desc in INTERFACE_SENSORS:
            enabled = name in default_on
            entities.append(IkuaiInterfaceSensor(coordinator, desc, name, enabled))
        if iface.get("is_wan"):
            for desc in WAN_EXTRA_SENSORS:
                entities.append(
                    IkuaiInterfaceSensor(coordinator, desc, name, name == first_wan)
                )
        if iface.get("is_wan") and iface.get("has_v6"):
            for desc in WAN_V6_SENSORS:
                entities.append(IkuaiInterfaceSensor(coordinator, desc, name, name == first_wan))

    for disk_id, disk in data.get("disks", {}).items():
        for desc in DISK_SENSORS:
            entities.append(IkuaiDiskSensor(coordinator, desc, disk_id))

    # 每终端速率（可选）
    if entry.options.get(CONF_ENABLE_CLIENTS):
        for mac in entry.options.get(CONF_TRACKERS) or {}:
            mac = normalize_mac(mac)
            if not mac:
                continue
            for desc in CLIENT_SENSORS:
                entities.append(IkuaiClientSensor(coordinator, desc, mac))

    async_add_entities(entities)

    # 旧版本把次要 WAN 口的传感器注册成默认禁用；现在配置存在就该亮。
    # 只清 integration 自己加的禁用标记，用户手动禁用的不动；
    # 解禁后重载一次条目让实体真正出现（重载后没有可解禁的，不会再触发）。
    registry = er.async_get(hass)
    unblocked = False
    candidates: list[str] = []
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain not in ("sensor", "binary_sensor"):
            continue
        if entity.disabled_by is None:
            continue
        candidates.append(f"{entity.entity_id}({entity.disabled_by})")
        # RegistryDisabler 在 HA 2026.12 改名 RegistryEntryDisabler，直接比字符串最稳
        if str(entity.disabled_by or "") != "integration":
            continue
        uid = entity.unique_id or ""
        if not any(
            uid.startswith(f"{coordinator.gwid}_iface_{wan}_")
            for wan in (data.get("configured_wans") or ())
        ):
            continue
        registry.async_update_entity(entity.entity_id, disabled_by=None)
        unblocked = True
    LOGGER.info(
        "iKuai WAN 传感器解禁检查: configured_wans=%s, 候选=%s, 解禁=%s",
        sorted(data.get("configured_wans") or ()),
        candidates,
        unblocked,
    )
    if unblocked:
        entry.async_create_task(hass, _reload_after_unblock(hass, entry))


async def _reload_after_unblock(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """解禁后稍等片刻再重载，避免和正在进行的 setup 撞车。"""
    await asyncio.sleep(3)
    await hass.config_entries.async_reload(entry.entry_id)


class IkuaiSystemSensor(IkuaiEntity, SensorEntity):
    """主设备传感器。"""

    entity_description: IkuaiSensorDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiSensorDescription) -> None:
        super().__init__(coordinator, main_device(coordinator), desc.key)
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.attr_fn:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class IkuaiExtensionSensor(IkuaiEntity, SensorEntity):
    """扩展服务分组：密码档 V4 增值能力（测速等）。"""

    entity_description: IkuaiSensorDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiSensorDescription) -> None:
        super().__init__(coordinator, extension_device(coordinator), f"ext_{desc.key}")
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.attr_fn:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class IkuaiNetworkSensor(IkuaiEntity, SensorEntity):
    """按数据源归组的网络类传感器。"""

    entity_description: IkuaiSensorDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiSensorDescription) -> None:
        # 按 Web 归属分组：静态绑定数量=DHCP 静态分配(网络配置)，
        # 今日总流量=终端监控；其余留在策略中心。
        if desc.key == "dhcp_static":
            device = interfaces_device(coordinator)
        elif desc.key == "traffic_today":
            device = clients_device(coordinator)
        else:
            device = security_device(coordinator)
        super().__init__(coordinator, device, f"net_{desc.key}")
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.attr_fn:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class IkuaiMaintenanceSensor(IkuaiEntity, SensorEntity):
    """系统维护子设备传感器。"""

    entity_description: IkuaiSensorDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiSensorDescription) -> None:
        super().__init__(coordinator, maintenance_device(coordinator), f"maint_{desc.key}")
        self.entity_description = desc

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.attr_fn:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


class IkuaiInterfaceSensor(IkuaiEntity, SensorEntity):
    """按网口生成的传感器。"""

    entity_description: IkuaiSensorDescription

    def __init__(
        self,
        coordinator: IkuaiCoordinator,
        desc: IkuaiSensorDescription,
        iface_name: str,
        enabled_default: bool,
    ) -> None:
        super().__init__(coordinator, interfaces_device(coordinator), f"iface_{iface_name}_{desc.key}")
        self.entity_description = desc
        self._iface_name = iface_name
        self._attr_translation_placeholders = {"iface": iface_name}
        self._attr_entity_registry_enabled_default = enabled_default

    @property
    def _iface(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("interfaces", {}).get(self._iface_name, {})

    @property
    def native_value(self) -> Any:
        if self.entity_description.key == "conn":
            return self._iface.get("connect_num")
        if self.entity_description.key == "wan_uptime":
            return _format_duration(self._wan_uptime_seconds())
        return self._iface.get(self.entity_description.key)

    def _wan_uptime_seconds(self) -> float | None:
        since = self._iface.get("connect_since")
        if not since:
            return None
        try:
            connected_at = datetime.fromtimestamp(int(since), dt_util.UTC)
        except (TypeError, ValueError, OSError, OverflowError):
            return None
        uptime = dt_util.utcnow() - connected_at
        if uptime < timedelta(0) or uptime > timedelta(days=3650):
            return None
        return uptime.total_seconds()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        iface = self._iface
        if self.entity_description.key == "upload":
            return {
                "ip": iface.get("ip"),
                "protocol": iface.get("protocol"),
                "connected": iface.get("connected"),
                "dropped_up": iface.get("updropped"),
            }
        if self.entity_description.key == "download":
            return {"dropped_down": iface.get("downdropped")}
        return None


class IkuaiDiskSensor(IkuaiEntity, SensorEntity):
    """磁盘传感器。"""

    entity_description: IkuaiSensorDescription

    def __init__(
        self,
        coordinator: IkuaiCoordinator,
        desc: IkuaiSensorDescription,
        disk_id: str,
    ) -> None:
        super().__init__(
            coordinator, maintenance_device(coordinator), f"disk_{disk_id}_{desc.key}"
        )
        self.entity_description = desc
        self._disk_id = disk_id

    @property
    def _disk(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("disks", {}).get(self._disk_id, {})

    @property
    def native_value(self) -> Any:
        return self._disk.get(self.entity_description.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if self.entity_description.key != "usage":
            return None
        disk = self._disk
        return {"partitions": disk.get("partitions", []), "system_disk": disk.get("system")}


class IkuaiClientSensor(IkuaiEntity, SensorEntity):
    """单个终端的实时速率。"""

    _attr_has_entity_name = False
    entity_description: IkuaiSensorDescription

    def __init__(
        self, coordinator: IkuaiCoordinator, desc: IkuaiSensorDescription, mac: str
    ) -> None:
        super().__init__(coordinator, main_device(coordinator), f"client_{mac}_{desc.key}")
        self.entity_description = desc
        self._mac = mac

    @property
    def name(self) -> str | None:
        client = (self.coordinator.data or {}).get("clients", {}).get(self._mac, {})
        label = client.get("name") or self._mac
        suffix = "下载" if self.entity_description.key == "download" else "上传"
        return f"{label} {suffix}"

    @property
    def _client(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("clients", {}).get(self._mac, {})

    @property
    def available(self) -> bool:
        return super().available and bool(self._client)

    @property
    def native_value(self) -> Any:
        return self._client.get(self.entity_description.key, 0)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        client = self._client
        return {
            "mac": self._mac,
            "ip": client.get("ip"),
            "vendor": client.get("vendor"),
            "interface": client.get("interface"),
            "online_since": client.get("online_since"),
            "total_up_mb": round(client.get("total_up", 0) / 1024 / 1024, 2),
            "total_down_mb": round(client.get("total_down", 0) / 1024 / 1024, 2),
        }
