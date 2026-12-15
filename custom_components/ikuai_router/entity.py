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


def disk_device(coordinator: IkuaiCoordinator, disk_id: str, model: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.gwid}_disk_{disk_id}")},
        name=f"存储 {model}",
        manufacturer="iKuai",
        model=model,
        via_device_id=coordinator.hub_device_id,
    )
