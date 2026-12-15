"""实体基类与设备信息。"""
from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IkuaiCoordinator


def dig(data: Any, *keys: str) -> Any:
    """按层级取值；任一层缺失或不是字典都返回 None。"""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def system(data: Any) -> dict[str, Any]:
    """取 system 段；固件差异可能整段缺失，统一返回空字典。"""
    value = dig(data, "system")
    return value if isinstance(value, dict) else {}


def compact(mapping: dict[str, Any]) -> dict[str, Any]:
    """去掉值为 None 的属性，别把一堆 null 塞进实体属性。"""
    return {key: value for key, value in mapping.items() if value is not None}


class IkuaiEntity(CoordinatorEntity[IkuaiCoordinator]):
    """所有实体的公共基类。"""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: IkuaiCoordinator,
        device_info: DeviceInfo,
        unique_key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.gwid}_{unique_key}"
        self._attr_device_info = device_info


def main_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    # 不传 name：主设备名由 __init__.py 统一管理并跟随固件版本刷新，
    # 实体注册时传旧标题会把设备名改回去
    return DeviceInfo(
        identifiers={(DOMAIN, coordinator.gwid)},
        manufacturer="iKuai",
        model="iKuai Router",
        sw_version=coordinator.sw_version,
        hw_version=coordinator.hw_version,
        configuration_url=coordinator.api.base_url,
    )


def interfaces_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_interfaces")},
        name="网络接口",
        manufacturer="iKuai",
        model="Interface Monitor",
        via_device_id=coordinator.hub_device_id,
    )


def security_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_security")},
        name="策略中心",
        manufacturer="iKuai",
        model="Access Control",
        via_device_id=coordinator.hub_device_id,
    )


def maintenance_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_maintenance")},
        name="系统管理",
        manufacturer="iKuai",
        model="Maintenance",
        via_device_id=coordinator.hub_device_id,
    )


def extension_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """扩展服务：密码档 V4 提供的测速/应用流量等增值能力。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_extension")},
        name="扩展服务",
        manufacturer="iKuai",
        model="Extension Services",
        via_device_id=coordinator.hub_device_id,
    )


def clients_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    # 终端监控：在线终端追踪器 + 今日总流量，数据源都是 monitor_lanip
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_clients")},
        name="终端监控",
        manufacturer="iKuai",
        model="LAN / Wi-Fi clients",
        via_device_id=coordinator.hub_device_id,
    )


def monitoring_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """监控中心：负载/全局流量/行为洞察（对齐 Web 4.0 一级菜单）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_monitoring")},
        name="监控中心",
        manufacturer="iKuai",
        model="Monitoring Center",
        via_device_id=coordinator.hub_device_id,
    )


def network_config_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """网络配置：DHCP/路由/接口（对齐 Web 4.0 一级菜单）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_network_config")},
        name="网络配置",
        manufacturer="iKuai",
        model="Network Configuration",
        via_device_id=coordinator.hub_device_id,
    )


def wireless_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """无线管理：AP 概况（对齐 Web 4.0 一级菜单）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_wireless")},
        name="无线管理",
        manufacturer="iKuai",
        model="Wireless Service",
        via_device_id=coordinator.hub_device_id,
    )


def log_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """日志告警：告警数量/各日志统计（对齐 Web 4.0 一级菜单）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_log")},
        name="日志告警",
        manufacturer="iKuai",
        model="Log & Alerts",
        via_device_id=coordinator.hub_device_id,
    )


def message_device(coordinator: IkuaiCoordinator) -> DeviceInfo:
    """消息通知：消息中心事件（对齐 Web 4.0 一级菜单）。"""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_message")},
        name="消息通知",
        manufacturer="iKuai",
        model="Messages",
        via_device_id=coordinator.hub_device_id,
    )


# 集中式分组路由：key → 分组名。实体 unique_id 不变，仅 device_info 改归属。
_GROUP_OF_KEY: dict[str, str] = {
    # 监控中心（负载 / 全局流量 / 终端行为）
    "cpu_load": "monitoring", "memory_usage": "monitoring", "uptime": "monitoring",
    "connection_count": "monitoring", "upload_speed": "monitoring",
    "download_speed": "monitoring", "total_upload": "monitoring",
    "total_download": "monitoring", "online_users": "monitoring",
    "traffic_today": "monitoring", "app_flow_top": "monitoring",
    "global_connections": "monitoring", "global_download": "monitoring",
    "global_upload": "monitoring", "global_total_down": "monitoring",
    "global_total_up": "monitoring", "cflow_today": "monitoring",
    # 网络配置（DHCP / 路由 / 接口）
    "dhcp_static": "network_config", "dhcp6_leases": "network_config",
    "wan_ip": "network_config", "dhcp_overview": "network_config",
    "static_route_count": "network_config", "route_table_count": "network_config",
    # 无线管理
    "ap_online": "wireless",
    # 日志告警
    "warnings": "log", "log_stats": "log",
    # 消息通知
    "message_center": "message",
    # 策略中心
    "terminal_types": "security", "rule_stats": "security",
    "upnp_lease_count": "security", "dnat_count": "security",
    "upnp_enabled": "security",
    # 系统管理
    "hardware_info": "maintenance", "vrrp_status": "maintenance",
    "temperature": "maintenance", "firmware_version": "maintenance",
    "upgrade_status": "maintenance", "latest_backup": "maintenance",
    "cpu_high": "monitoring", "memory_high": "monitoring",
    "log_disk_low": "maintenance", "firmware_update": "maintenance",
    "reboot": "maintenance", "check_upgrade": "maintenance",
    "backup": "maintenance", "start_upgrade": "maintenance",
    # 扩展服务
    "snmp_status": "extension", "watchdog_status": "extension",
    "speedtest_download": "extension", "speedtest": "extension",
    # 网络配置（接口/线路）
    "reconnect_wan": "network_config", "wan_connectivity": "network_config",
    "port_link": "network_config",
    # 策略中心（MAC/ACL）
    "mac_block": "security", "mac_unblock": "security",
    # 事件
    "terminal_presence": "monitoring", "system_log": "log",
    "ddns_log": "log", "wireless_log": "log",
}

_GROUP_DEVICE_FN = {
    "monitoring": monitoring_device,
    "network_config": network_config_device,
    "wireless": wireless_device,
    "log": log_device,
    "message": message_device,
    "security": security_device,
    "maintenance": maintenance_device,
    "extension": extension_device,
    "clients": clients_device,
    "main": main_device,
}


def device_for_key(coordinator: IkuaiCoordinator, key: str, default: str = "main") -> DeviceInfo:
    """按 Web 4.0 菜单把实体归到对应设备分组。"""
    return _GROUP_DEVICE_FN[_GROUP_OF_KEY.get(key, default)](coordinator)


def disk_device(coordinator: IkuaiCoordinator, disk_id: str, model: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_disk_{disk_id}")},
        name=f"存储 {model}",
        manufacturer="iKuai",
        model=model,
        via_device_id=coordinator.hub_device_id,
    )
