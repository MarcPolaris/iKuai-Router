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
    device_for_key,
    dig,
    extension_device,
    interfaces_device,
    main_device,
    maintenance_device,
    network_config_device,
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
    attrs: dict[str, Any] = {}
    if rows:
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
        if top:
            attrs["top_apps"] = top
    # Web 首页「应用/协议流量排行」卡：10 类应用流量分布（homepage 接口）。
    # 该 TYPE 响应比 sysstat/terminal 多包一层：{"app_flow": {"app_flow": [...]}}
    cats = dig(data, "homepage", "app_flow", "app_flow")
    if isinstance(cats, dict):
        cats = cats.get("app_flow")
    if isinstance(cats, list) and cats and isinstance(cats[0], dict):
        attrs["分类分布"] = compact(cats[0])
    return attrs


def _traffic_today_attrs(d: dict[str, Any]) -> dict[str, Any]:
    """今日总流量属性：汇总 + Web 首页「终端流量排行 TOP20」明细。"""
    attrs: dict[str, Any] = {
        "clients": d["traffic"]["client_count"],
        "top_talker": d["traffic"]["top_name"],
        "ranking": d["traffic"]["ranking"],
    }
    rows = dig(d, "homepage", "terminal", "terminal")
    if isinstance(rows, list) and rows:
        top20: list[Any] = []
        for r in rows[:20]:
            if not isinstance(r, dict):
                continue
            top20.append(
                compact(
                    {
                        "终端": r.get("termname") or r.get("hostname") or r.get("ip_addr"),
                        "ip": r.get("ip_addr"),
                        "mac": r.get("mac"),
                        "类型": r.get("client_type"),
                        "总流量_GB": round(
                            (float(r.get("sum_total") or 0)) / 1e9, 2
                        ),
                        "下行_GB": round(
                            (float(r.get("sum_total_down") or 0)) / 1e9, 2
                        ),
                        "上行_GB": round(
                            (float(r.get("sum_total_up") or 0)) / 1e9, 2
                        ),
                    }
                )
            )
        if top20:
            attrs["TOP20排行"] = top20
    return attrs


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


def _extra_rows(data: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """从 extras.<name> 里取记录列表，兼容 data / list 外壳。"""
    raw = dig(data, "extras", name)
    if isinstance(raw, dict):
        rows = raw.get("data")
        if isinstance(rows, list):
            return [r for r in rows if isinstance(r, dict)]
    return []


def _hardware_value(data: dict[str, Any]) -> Any:
    """硬件信息传感器：state = CPU 型号。"""
    hw = data.get("hardware") or {}
    return hw.get("cpumodel") if isinstance(hw, dict) else None


def _hardware_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """硬件规格属性：核心/频率/缓存/主板/内存/硬盘/PCI（不写库由类声明）。"""
    hw = data.get("hardware") or {}
    if not isinstance(hw, dict) or not hw:
        return {}
    attrs = {
        "cpu_bits": hw.get("cpubit"),
        "cpu_mhz": hw.get("cpumhz"),
        "cpu_cache": hw.get("cpucache"),
        "cpu_cores": hw.get("cpucores"),
        "cpu_threads": hw.get("cputhread"),
        "mainboard": hw.get("mainboard"),
        "memory_mb": hw.get("memory"),
        "hdd": hw.get("hdd"),
    }
    pci = dig(data, "hardware") or {}
    pci_info = pci.get("pciinfo") if isinstance(pci, dict) else None
    if isinstance(pci_info, dict) and pci_info:
        attrs["pci_devices"] = pci_info
    return compact(attrs)


def _dhcp_overview_value(data: dict[str, Any]) -> Any:
    """DHCP 总览：已启用的服务端数量。"""
    servers = _extra_rows(data, "dhcp_overview")
    if servers:
        return sum(1 for s in servers if str(s.get("enabled", "")).lower() in ("yes", "1", "true"))
    return None


def _dhcp_overview_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """DHCP 明细：租约数/静态数/地址池（列表截断，属性不写库）。"""
    servers = _extra_rows(data, "dhcp_overview")
    leases = _extra_rows(data, "dhcp_leases")
    attrs: dict[str, Any] = {}
    if servers:
        attrs["servers"] = [
            compact({
                "interface": s.get("interface"),
                "addr_pool": s.get("addr_pool"),
                "gateway": s.get("gateway"),
                "netmask": s.get("netmask"),
                "dns1": s.get("dns1"),
                "dns2": s.get("dns2"),
                "lease": s.get("lease"),
            })
            for s in servers[:5]
        ]
    if leases or dig(data, "extras", "dhcp_leases") is not None:
        attrs["lease_total"] = len(leases)
        attrs["leases"] = [
            compact({
                "ip": r.get("ip_addr"), "mac": r.get("mac"),
                "hostname": r.get("hostname"), "interface": r.get("interface"),
            })
            for r in leases[:50]
        ]
    return attrs


def _route_count(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "route_table")
    return len(rows) if dig(data, "extras", "route_table") is not None else None


def _static_route_count(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "static_routes")
    return len(rows) if dig(data, "extras", "static_routes") is not None else None


def _upnp_lease_count(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "upnp_leases")
    return len(rows) if dig(data, "extras", "upnp_leases") is not None else None


def _dnat_count(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "dnat")
    return len(rows) if dig(data, "extras", "dnat") is not None else None


def _dnat_attrs(data: dict[str, Any]) -> dict[str, Any]:
    """端口映射明细：名称/协议/外部端口 → 内网地址，含启用状态。"""
    rules: list[Any] = []
    for r in _extra_rows(data, "dnat"):
        rules.append(
            compact(
                {
                    "id": r.get("id"),
                    "name": r.get("tagname") or r.get("comment"),
                    "comment": r.get("comment"),
                    "protocol": r.get("protocol"),
                    "external_port": r.get("wan_port"),
                    "internal": (
                        f"{r.get('lan_addr')}:{r.get('lan_port')}" if r.get("lan_addr") else None
                    ),
                    "interface": r.get("interface"),
                    "enabled": str(r.get("enabled", "")).lower() == "yes",
                }
            )
        )
    return {"rules": rules or None}


def _rule_stats_value(data: dict[str, Any]) -> Any:
    """规则总数：目前取网址黑名单条数（用户真机有数据）。"""
    rows = _extra_rows(data, "rule_tables")
    return len(rows) if dig(data, "extras", "rule_tables") is not None else None


def _log_stats_value(data: dict[str, Any]) -> Any:
    """日志条数：系统日志条数（真机有数据，最近一条进属性）。"""
    rows = _extra_rows(data, "syslog")
    return len(rows) if dig(data, "extras", "syslog") is not None else None


def _format_log_time(value: Any) -> str | None:
    """日志时间：路由器给的是秒级时间戳，转成本地时间字符串；本来就不是时间戳的原样返回。"""
    try:
        return datetime.fromtimestamp(
            int(value), dt_util.DEFAULT_TIME_ZONE
        ).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError, OverflowError):
        return str(value).strip() if value else None


def _log_stats_attrs(data: dict[str, Any]) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    for name, label in (("syslog", "system_log"), ("dial_log", "dial_log"), ("terminal_log", "terminal_log")):
        rows = _extra_rows(data, name)
        if not rows:
            continue
        attrs[f"{label}_total"] = len(rows)
        last = rows[-1]
        content = str(last.get("content") or last.get("termname") or "").strip()
        # 之前是 {"content": …, "time": 秒级时间戳} 字典，详情页里显示成一串原始数字；
        # 现在合成一行可读文字：本地时间 + 内容
        text = " ".join(part for part in (_format_log_time(last.get("timestamp") or last.get("date_time")), content) if part)
        if text:
            attrs[f"{label}_last"] = text
    return attrs


def _cflow_today(data: dict[str, Any]) -> Any:
    today = dig(data, "extras", "cflow", "data", "today")
    if isinstance(today, dict):
        try:
            return int(today.get("conn_cnt") or 0)
        except (TypeError, ValueError):
            return None
    return None


def _snmp_status(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "snmp")
    if not rows:
        return None
    enabled = str(rows[0].get("enabled", "")).lower()
    return "开启" if enabled in ("yes", "1", "true") else "关闭"


def _watchdog_status(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "watchdog")
    if not rows:
        return None
    enabled = str(rows[0].get("watchdog", "")).lower()
    return "开启" if enabled in ("yes", "1", "true") else "关闭"


def _vrrp_status(data: dict[str, Any]) -> Any:
    rows = _extra_rows(data, "vrrp")
    if not rows:
        return None
    enabled = str(rows[0].get("enabled", "")).lower()
    return "开启" if enabled in ("yes", "1", "true") else "关闭"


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
    # 大属性（列表/明细）不写 recorder 数据库，状态机与卡片照常可读
    unrecorded: bool = False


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


def _health_score(d: dict[str, Any]) -> Any:
    """综合健康分：真实来源是路由体检（扩展服务-工具箱-路由体检）。

    homepage comprehensive_health 的 health_score 即 Web 首页展示的分数；
    score=-1（从未体检/已清空）→ unknown，不再用本地公式测算。
    """
    score = dig(d, "homepage", "comprehensive_health", "comprehensive_health", "health_score")
    if score is None or float(score) < 0:
        return None
    return round(float(score))


_SYS_CHECK_NAMES = (
    ("disk_status", "磁盘"),
    ("memory_status", "内存"),
    ("internet_status", "外网线路"),
    ("dhcp_discover_status", "DHCP 服务"),
    ("pppoe_discover_status", "PPPoE 服务"),
    ("arp_status", "网关冲突"),
    ("cloud_link_status", "爱快云连接"),
)
def _overview_attrs(d: dict[str, Any]) -> dict[str, Any]:
    """综合健康分聚合卡：路由体检明细 + Web 首页系统信息，一张卡看全貌。"""
    system = d.get("system", {})
    traffic = d.get("traffic", {})
    backup = d.get("backup", {})
    check = dig(d, "homepage", "comprehensive_health", "comprehensive_health") or {}
    raw_check = d.get("syscheck") or {}
    # 体检各检查项状态：只展示已检的项（路由器会把历史结果清空，清空后为 -1）
    detail: dict[str, str] = {}
    for field, label in _SYS_CHECK_NAMES:
        status = str(raw_check.get(field))
        if status == "1":
            detail[label] = "正常"
        elif status == "0":
            detail[label] = "异常"
    if not detail:
        detail = {}  # 全部待检（已清空）时省略，保留历史分数即可
    check_time = check.get("last_check_time")
    if check_time:
        try:
            # 用 HA 配置的时区格式化：之前用 UTC，东八区显示会比实际早 8 小时
            check_time = datetime.fromtimestamp(
                int(check_time), dt_util.DEFAULT_TIME_ZONE
            ).strftime("%Y-%m-%d %H:%M")
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    # Web 首页 sysstat：固件完整信息（homepage 接口，老固件/令牌档为空）
    verinfo = dig(d, "homepage", "sysstat", "sysstat", "verinfo") or {}
    attrs: dict[str, Any] = {
        "数据来源": "路由体检（扩展服务-工具箱-路由体检）",
        "最后体检时间": check_time,
        "异常项数": check.get("abnormal_count"),
        "体检明细": detail or None,
        "体检摘要": (raw_check.get("internet_res") or None),
        "固件": system.get("ver_string"),
        "固件构建日期": verinfo.get("build_date"),
        "架构": "-".join(x for x in (verinfo.get("arch"), verinfo.get("sysbit")) if x) or None,
        "企业版": bool(verinfo.get("is_enterprise")) if verinfo else None,
        "主机名": dig(d, "homepage", "sysstat", "sysstat", "hostname"),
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


def _conn_current(d: dict[str, Any]) -> dict[str, Any]:
    """首页「在线连接状态」卡：连接数/TCP/UDP/有线终端/无线终端。"""
    cur = dig(d, "homepage", "connection_current", "connection_current")
    return cur if isinstance(cur, dict) else {}


def _wlan_health(d: dict[str, Any]) -> dict[str, Any]:
    """首页「WLAN 健康概览」卡：AP 总数/在线离线/无线终端健康分布。"""
    raw = dig(d, "homepage", "wlan_health_overview", "wlan_health_overview")
    return raw if isinstance(raw, dict) else {}


def _wan_quality_samples(d: dict[str, Any], iface: str) -> list[dict[str, Any]]:
    """首页「WAN 链路质量」历史采样：按时延图数据，按分钟一条。"""
    rows = dig(d, "homepage", "wan_quality_history", "wan_quality_history")
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("interface") == iface]


def _wan_quality_value(iface: str) -> Callable[[dict[str, Any]], Any]:
    """指定 WAN 口的实时时延（最新采样 rtt，毫秒）。"""

    def _value(d: dict[str, Any]) -> Any:
        rows = _wan_quality_samples(d, iface)
        if not rows:
            return None
        latest = max(rows, key=lambda r: float(r.get("timestamp") or 0))
        try:
            return round(float(latest.get("rtt")), 2)
        except (TypeError, ValueError):
            return None

    return _value


def _wan_quality_attrs(iface: str) -> Callable[[dict[str, Any]], dict[str, Any]]:
    """链路质量属性：抖动/丢包率/最后采样时间/最近样本数。"""

    def _attrs(d: dict[str, Any]) -> dict[str, Any]:
        rows = _wan_quality_samples(d, iface)
        if not rows:
            return {}
        latest = max(rows, key=lambda r: float(r.get("timestamp") or 0))
        try:
            drop = float(latest.get("drop_rate") or 0)
            drop = round(drop * 100, 2) if drop <= 1 else drop
        except (TypeError, ValueError):
            drop = None
        try:
            # 同上：本地时区，不是 UTC
            ts = datetime.fromtimestamp(
                int(latest.get("timestamp")), dt_util.DEFAULT_TIME_ZONE
            ).strftime("%H:%M:%S")
        except (TypeError, ValueError, OSError, OverflowError):
            ts = None
        try:
            jitter = round(float(latest.get("jitter")), 2)
        except (TypeError, ValueError):
            jitter = None
        return compact(
            {
                "时延_毫秒": latest.get("rtt"),
                "抖动_毫秒": jitter,
                "丢包率_%": drop,
                "最后采样时间": ts,
                "最近样本数": len(rows),
            }
        )

    return _attrs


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
            {
                "cores": system(d).get("cpu_cores"),
                "per_core": system(d).get("cpu_per_core"),
                "freq": system(d).get("freq"),
            }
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
        icon="mdi:heart-pulse",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_health_score,
        attr_fn=_overview_attrs,
    ),
    # 首页「在线连接状态」卡：TCP/UDP 连接数 + 有线/无线终端数
    IkuaiSensorDescription(
        key="tcp_connections",
        translation_key="tcp_connections",
        icon="mdi:lan-connect",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="个",
        value_fn=lambda d: _to_int_none(_conn_current(d).get("tcp_connect_num")),
    ),
    IkuaiSensorDescription(
        key="udp_connections",
        translation_key="udp_connections",
        icon="mdi:lan",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="个",
        value_fn=lambda d: _to_int_none(_conn_current(d).get("udp_connect_num")),
    ),
    IkuaiSensorDescription(
        key="wired_terminals",
        translation_key="wired_terminals",
        icon="mdi:ethernet",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: _to_int_none(_conn_current(d).get("ip_wired")),
    ),
    IkuaiSensorDescription(
        key="wireless_terminals",
        translation_key="wireless_terminals",
        icon="mdi:access-point-network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: _to_int_none(_conn_current(d).get("ip_wireless")),
    ),
    # 首页「WLAN 健康概览」卡：AP 总数 + 无线终端健康分布
    IkuaiSensorDescription(
        key="wlan_health",
        translation_key="wlan_health",
        icon="mdi:wifi-star",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="台",
        value_fn=lambda d: _to_int_none(_wlan_health(d).get("ap_count")),
        attr_fn=lambda d: _wlan_health_attrs(d),
    ),
)


def _to_int_none(value: Any) -> Any:
    try:
        return int(float(value)) if value not in (None, "", "--") else None
    except (TypeError, ValueError):
        return None


def _wlan_health_attrs(d: dict[str, Any]) -> dict[str, Any]:
    raw = _wlan_health(d)
    if not raw:
        return {}
    return compact(
        {
            "AP总数": raw.get("ap_count"),
            "AP在线": raw.get("ap_online"),
            "AP离线": raw.get("ap_offline"),
            "在线终端": raw.get("clt_count"),
            "2.4G终端": raw.get("clt_count_2g"),
            "5G终端": raw.get("clt_count_5g"),
            "健康良好": raw.get("clt_health_good"),
            "健康一般": raw.get("clt_health_normal"),
            "健康较差": raw.get("clt_health_poor"),
            "高干扰AP": raw.get("high_interference_ap"),
            "高负载AP": raw.get("high_load_ap"),
        }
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

WEB4_SENSORS: Final = (
    # 系统管理：硬件信息
    IkuaiSensorDescription(
        key="hardware_info",
        translation_key="hardware_info",
        icon="mdi:chip",
        value_fn=_hardware_value,
        attr_fn=_hardware_attrs,
        unrecorded=True,
    ),
    IkuaiSensorDescription(
        key="vrrp_status",
        translation_key="vrrp_status",
        icon="mdi:server-network",
        value_fn=_vrrp_status,
    ),
    # 网络配置
    IkuaiSensorDescription(
        key="dhcp_overview",
        translation_key="dhcp_overview",
        icon="mdi:ip-network",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_dhcp_overview_value,
        attr_fn=_dhcp_overview_attrs,
        unrecorded=True,
    ),
    IkuaiSensorDescription(
        key="static_route_count",
        translation_key="static_route_count",
        icon="mdi:routes",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_static_route_count,
    ),
    IkuaiSensorDescription(
        key="route_table_count",
        translation_key="route_table_count",
        icon="mdi:table",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_route_count,
    ),
    # 策略中心
    IkuaiSensorDescription(
        key="upnp_lease_count",
        translation_key="upnp_lease_count",
        icon="mdi:network-outline",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_upnp_lease_count,
    ),
    IkuaiSensorDescription(
        key="dnat_count",
        translation_key="dnat_count",
        icon="mdi:network",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_dnat_count,
        attr_fn=_dnat_attrs,
    ),
    IkuaiSensorDescription(
        key="rule_stats",
        translation_key="rule_stats",
        icon="mdi:shield-check",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_rule_stats_value,
    ),
    # 日志告警
    IkuaiSensorDescription(
        key="log_stats",
        translation_key="log_stats",
        icon="mdi:file-document-outline",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_log_stats_value,
        attr_fn=_log_stats_attrs,
        unrecorded=True,
    ),
    # 监控中心
    IkuaiSensorDescription(
        key="cflow_today",
        translation_key="cflow_today",
        icon="mdi:chart-line",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="条",
        value_fn=_cflow_today,
    ),
    # 扩展服务
    IkuaiSensorDescription(
        key="snmp_status",
        translation_key="snmp_status",
        icon="mdi:monitor-eye",
        value_fn=_snmp_status,
    ),
    IkuaiSensorDescription(
        key="watchdog_status",
        translation_key="watchdog_status",
        icon="mdi:heart-pulse",
        value_fn=_watchdog_status,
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
        device_class=SensorDeviceClass.DATA_SIZE,
        native_unit_of_measurement=UnitOfInformation.MEGABYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIGABYTES,
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
        value_fn=lambda d: d["traffic"]["total_mb"],
        attr_fn=_traffic_today_attrs,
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

    # Web 4.0 增值端点：老固件/令牌档无数据 → value None，安全降级
    for desc in WEB4_SENSORS:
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
            # WAN 链路质量（时延/抖动/丢包率）：每个已配置 WAN 口一个，动态跟随
            if name in configured_wans or name == first_wan:
                entities.append(IkuaiWanQualitySensor(coordinator, name))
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
        super().__init__(coordinator, device_for_key(coordinator, desc.key, "main"), desc.key)
        self.entity_description = desc
        if desc.icon:
            # 显式落 _attr_icon：部分前端卡片只认状态机 icon，description icon 会漏
            self._attr_icon = desc.icon
        if desc.unrecorded:
            # HA: 属性不进 recorder，避免大明细撑爆历史库（状态机/卡片可读）
            self._unrecorded_attributes = frozenset({"*"})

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
        super().__init__(coordinator, device_for_key(coordinator, desc.key, "extension"), f"ext_{desc.key}")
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
        # 按 Web 4.0 一级菜单归组（集中路由见 entity.device_for_key）
        super().__init__(coordinator, device_for_key(coordinator, desc.key, "security"), f"net_{desc.key}")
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
        # lan/wan 口实体归「系统概览」（对齐 Web 首页接口卡片），
        # vnet 等虚拟口留在「网络配置」
        if iface_name.startswith(("lan", "wan")):
            device = main_device(coordinator)
        else:
            device = network_config_device(coordinator)
        super().__init__(coordinator, device, f"iface_{iface_name}_{desc.key}")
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


class IkuaiWanQualitySensor(IkuaiEntity, SensorEntity):
    """WAN 链路质量：实时时延（毫秒），属性带抖动/丢包率（首页同源数据）。"""

    _attr_icon = "mdi:pulse"

    def __init__(self, coordinator: IkuaiCoordinator, iface_name: str) -> None:
        super().__init__(coordinator, main_device(coordinator), f"wan_quality_{iface_name}")
        self._iface_name = iface_name
        self._attr_translation_key = "wan_quality"
        self._attr_translation_placeholders = {"iface": iface_name}
        self._attr_native_unit_of_measurement = "ms"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2

    @property
    def native_value(self) -> Any:
        return _wan_quality_value(self._iface_name)(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return _wan_quality_attrs(self._iface_name)(self.coordinator.data)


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
        super().__init__(coordinator, clients_device(coordinator), f"client_{mac}_{desc.key}")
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
