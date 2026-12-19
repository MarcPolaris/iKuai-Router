"""iKuai Router 二元传感器平台（告警与状态）。"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_CPU_THRESHOLD,
    CONF_DISK_THRESHOLD,
    CONF_ENABLE_CLIENTS,
    CONF_MEM_THRESHOLD,
    CONF_TRACKERS,
    DEFAULT_CPU_THRESHOLD,
    DEFAULT_DISK_THRESHOLD,
    DEFAULT_MEM_THRESHOLD,
)
from .coordinator import IkuaiCoordinator, normalize_mac
from .entity import (
    IkuaiEntity,
    clients_device,
    compact,
    device_for_key,
    dig,
    main_device,
    network_config_device,
    system,
)


@dataclass(frozen=True, kw_only=True)
class IkuaiBinaryDescription(BinarySensorEntityDescription):
    """带取值函数的二元传感器描述。"""

    is_on_fn: Callable[[dict[str, Any], ConfigEntry], bool] = lambda _d, _e: False
    attr_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None
    in_maintenance: bool = False


def _threshold(entry: ConfigEntry, key: str, default: int) -> float:
    try:
        return float(entry.options.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def _firewall_enabled(data: dict[str, Any]) -> bool | None:
    """防火墙总开关（firewall TYPE=status：1 开 / 0 关）；无数据返回 None→unknown。"""
    value = dig(data, "extras", "firewall_status", "status")
    return None if value is None else int(value) == 1


ALERT_SENSORS: Final = (
    IkuaiBinaryDescription(
        key="cpu_high",
        translation_key="cpu_high",
        icon="mdi:speedometer",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda d, e: (system(d).get("cpu_load") or 0)
        >= _threshold(e, CONF_CPU_THRESHOLD, DEFAULT_CPU_THRESHOLD),
        attr_fn=lambda d: {"cpu_load": system(d).get("cpu_load")},
    ),
    IkuaiBinaryDescription(
        key="memory_high",
        translation_key="memory_high",
        icon="mdi:memory",
        device_class=BinarySensorDeviceClass.PROBLEM,
        is_on_fn=lambda d, e: (system(d).get("memory_usage") or 0)
        >= _threshold(e, CONF_MEM_THRESHOLD, DEFAULT_MEM_THRESHOLD),
        attr_fn=lambda d: dict(system(d).get("memory_detail") or {}),
    ),    IkuaiBinaryDescription(
        key="log_disk_low",
        translation_key="log_disk_low",
        icon="mdi:harddisk-remove",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda d, e: (dig(d, "system", "log_disk", "use_percent") or 0)
        >= _threshold(e, CONF_DISK_THRESHOLD, DEFAULT_DISK_THRESHOLD),
        attr_fn=lambda d: dict(system(d).get("log_disk") or {}),
    ),
    IkuaiBinaryDescription(
        key="firewall_status",
        translation_key="firewall_status",
        icon="mdi:shield-outline",
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda d, e: _firewall_enabled(d),
        attr_fn=lambda d: {"raw": dig(d, "extras", "firewall_status", "status")},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: IkuaiCoordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []

    for desc in ALERT_SENSORS:
        entities.append(IkuaiAlertSensor(coordinator, desc))

    for iface_name, iface in (coordinator.data or {}).get("interfaces", {}).items():
        if iface.get("is_wan"):
            entities.append(IkuaiWanConnectivitySensor(coordinator, iface_name))

    # 密码档 V4 扩展：每物理网口的链路状态（ether_info）
    for port_name, port in (coordinator.data or {}).get("ports", {}).items():
        if isinstance(port, dict):
            entities.append(IkuaiPortLinkSensor(coordinator, port_name))

    if entry.options.get(CONF_ENABLE_CLIENTS):
        for mac in entry.options.get(CONF_TRACKERS) or {}:
            mac = normalize_mac(mac)
            if mac:
                entities.append(IkuaiClientOnlineSensor(coordinator, mac))

    async_add_entities(entities)


class IkuaiAlertSensor(IkuaiEntity, BinarySensorEntity):
    """主设备告警类二元传感器。"""

    entity_description: IkuaiBinaryDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiBinaryDescription) -> None:
        device = device_for_key(coordinator, desc.key, "maintenance" if desc.in_maintenance else "main")
        super().__init__(coordinator, device, f"alert_{desc.key}")
        self.entity_description = desc

    @property
    def is_on(self) -> bool:
        return self.entity_description.is_on_fn(self.coordinator.data, self.coordinator.entry)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self.entity_description.attr_fn:
            return None
        return self.entity_description.attr_fn(self.coordinator.data)


def _format_connect_since(value: Any) -> Any:
    """WAN 连接建立时间：路由器给的是秒级时间戳字符串，转成本地时间；解析不了（如 "--"）原样返回。"""
    try:
        stamp = datetime.fromtimestamp(int(str(value)), dt_util.DEFAULT_TIME_ZONE)
    except (TypeError, ValueError, OSError, OverflowError):
        return value
    return stamp.strftime("%Y-%m-%d %H:%M:%S")


class IkuaiWanConnectivitySensor(IkuaiEntity, BinarySensorEntity):
    """每条 WAN 线路的连通性。"""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "wan_connectivity"

    def __init__(self, coordinator: IkuaiCoordinator, iface_name: str) -> None:
        # 线路状态跟随接口实体并入「系统概览」（对齐 Web 首页接口卡片）
        super().__init__(coordinator, main_device(coordinator), f"wan_conn_{iface_name}")
        self._iface_name = iface_name
        self._attr_translation_placeholders = {"iface": iface_name}
        self._attr_icon = "mdi:wan"

    @property
    def _iface(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("interfaces", {}).get(self._iface_name, {})

    @property
    def is_on(self) -> bool:
        return bool(self._iface.get("connected"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        iface = self._iface
        return {
            "ip": iface.get("ip"),
            "gateway": iface.get("gateway"),
            "protocol": iface.get("protocol"),
            "auto_switch": iface.get("auto_switch"),
            "message": iface.get("errmsg"),
            "uptime_since": _format_connect_since(iface.get("connect_since")),
        }


class IkuaiPortLinkSensor(IkuaiEntity, BinarySensorEntity):
    """物理网口链路状态（V4 ether_info；速率/双工/驱动进属性）。

    虚拟机网卡 speed 为 -1，属正常；链路是唯一可靠信号。
    """

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_translation_key = "port_link"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: IkuaiCoordinator, port: str) -> None:
        super().__init__(coordinator, network_config_device(coordinator), f"port_link_{port}")
        self._port = port
        self._attr_translation_placeholders = {"port": port}
        self._attr_icon = "mdi:ethernet"

    @property
    def _info(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("ports", {}).get(self._port, {})

    @property
    def is_on(self) -> bool:
        return bool((self.coordinator.data or {}).get("ports", {}).get(self._port, {}).get("link"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self._info
        return compact(
            {
                "interface": info.get("interface"),
                "speed": info.get("speed"),
                "duplex": info.get("duplex"),
                "mac": info.get("mac"),
                "model": info.get("model"),
                "driver": info.get("driver"),
            }
        )


class IkuaiClientOnlineSensor(IkuaiEntity, BinarySensorEntity):
    """终端在线状态（带离线宽限）。"""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_has_entity_name = False
    # 名字是「终端名 在线」（动态），translation_key 只用来让属性名走翻译文件
    _attr_translation_key = "client_online"

    def __init__(self, coordinator: IkuaiCoordinator, mac: str) -> None:
        super().__init__(coordinator, clients_device(coordinator), f"client_online_{mac}")
        self._mac = mac

    @property
    def name(self) -> str | None:
        client = (self.coordinator.data or {}).get("clients", {}).get(self._mac, {})
        return f"{client.get('name') or self._mac} 在线"

    @property
    def is_on(self) -> bool:
        # 实时表在线 → 在线；离线宽限期内（协调器标了 grace）也算在线。
        # 宽限期外的「记忆」记录不带 grace，不能当在线依据
        data = self.coordinator.data or {}
        if self._mac in data.get("clients_online", {}):
            return True
        client = data.get("clients", {}).get(self._mac) or {}
        return client.get("grace") is True

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        client = (self.coordinator.data or {}).get("clients", {}).get(self._mac, {})
        return {
            "mac": self._mac,
            "ip": client.get("ip"),
            "vendor": client.get("vendor"),
            "interface": client.get("interface"),
            "buffered": client.get("offline_buffering", False),
        }
