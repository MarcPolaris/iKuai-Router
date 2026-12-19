"""iKuai Router 开关平台：MAC 规则、ARP 绑定校验、智能流控。"""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import IkuaiError
from .const import LOGGER
from .coordinator import IkuaiCoordinator
from .entity import IkuaiEntity, security_device
from .legacy import IkuaiLegacyError


async def _write(func: Any, *args: Any) -> Any:
    """开关的写操作统一报错：路由器拒绝（无权限 / 参数非法）或网络失败时抛
    HomeAssistantError，界面能提示失败，而不是开关悄悄弹回去。"""
    try:
        return await func(*args)
    except (IkuaiError, IkuaiLegacyError) as err:
        raise HomeAssistantError(f"iKuai 操作失败：{err}") from err


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: IkuaiCoordinator = entry.runtime_data
    added: set[str] = set()

    # -------------------------------------------------- 传统接口开关（可选）
    if coordinator.legacy is not None:
        async_add_entities(
            [
                IkuaiLegacySwitch(coordinator, "arp_filter"),
                IkuaiLegacySwitch(coordinator, "stream_control"),
                IkuaiLegacySwitch(coordinator, "upnp"),
            ]
        )

    # -------------------------------------------------- 端口映射动态开关（密码档）
    @callback
    def _sync_dnat() -> None:
        raw = (coordinator.data or {}).get("extras", {}).get("dnat")
        # 成功响应一定带 data 键（真机实测 {"data": [...]}）。没有 data 说明本轮拉取
        # 失败/被限流，或该固件没有这个端点——此时不能当成"规则全删了"去删实体，
        # 否则一次抖动就会删光开关，重建后用户改过的实体 ID / 图标全部丢失
        if not isinstance(raw, dict) or "data" not in raw:
            return
        rows = [r for r in (raw.get("data") or []) if isinstance(r, dict)]

        new_entities = []
        for rule in rows:
            rule_id = str(rule.get("id", ""))
            if not rule_id:
                continue
            uid = f"{coordinator.gwid}_dnat_{rule_id}"
            if uid not in added:
                new_entities.append(IkuaiDnatRuleSwitch(coordinator, rule_id, uid))
                added.add(uid)
        if new_entities:
            async_add_entities(new_entities)

        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain != "switch" or "_dnat_" not in (entity.unique_id or ""):
                continue
            valid = {f"{coordinator.gwid}_dnat_{str(r.get('id'))}" for r in rows}
            if entity.unique_id not in valid:
                LOGGER.debug("移除已删除的端口映射实体 %s", entity.entity_id)
                registry.async_remove(entity.entity_id)
                added.discard(entity.unique_id)

    _sync_dnat()
    entry.async_on_unload(coordinator.async_add_listener(_sync_dnat))

    # -------------------------------------------------- MAC 规则动态开关
    @callback
    def _sync_rules() -> None:
        rules = (coordinator.data or {}).get("security", {}).get("rules", {})
        valid = {f"{coordinator.gwid}_macrule_{rid}" for rid in rules}

        new_entities = []
        for rule_id in rules:
            uid = f"{coordinator.gwid}_macrule_{rule_id}"
            if uid not in added:
                new_entities.append(IkuaiMacRuleSwitch(coordinator, rule_id, uid))
                added.add(uid)
        if new_entities:
            async_add_entities(new_entities)

        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain != "switch" or "_macrule_" not in (entity.unique_id or ""):
                continue
            if entity.unique_id not in valid:
                LOGGER.debug("移除已删除的 MAC 规则实体 %s", entity.entity_id)
                registry.async_remove(entity.entity_id)
                added.discard(entity.unique_id)

    _sync_rules()
    entry.async_on_unload(coordinator.async_add_listener(_sync_rules))


class IkuaiDnatRuleSwitch(IkuaiEntity, SwitchEntity):
    """一条端口映射（dnat）规则的启用开关：家庭自动化里开关某条映射。"""

    _attr_translation_key = "dnat_rule"
    _attr_icon = "mdi:lan"

    def __init__(self, coordinator: IkuaiCoordinator, rule_id: str, uid: str) -> None:
        super().__init__(coordinator, security_device(coordinator), f"dnat_{rule_id}")
        self._attr_unique_id = uid
        self._rule_id = rule_id

    @property
    def _rule(self) -> dict[str, Any]:
        raw = (self.coordinator.data or {}).get("extras", {}).get("dnat")
        if not isinstance(raw, dict):
            return {}
        for r in raw.get("data") or []:
            if isinstance(r, dict) and str(r.get("id")) == self._rule_id:
                return r
        return {}

    @property
    def name(self) -> str | None:
        rule = self._rule
        return rule.get("tagname") or rule.get("comment") or f"端口映射 {self._rule_id}"

    @property
    def is_on(self) -> bool:
        return str(self._rule.get("enabled", "")).lower() == "yes"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, value: bool) -> None:
        legacy = self.coordinator.legacy
        if legacy is None:
            return
        await _write(legacy.set_dnat_rule_enabled, int(self._rule_id), value)
        await self.coordinator.async_request_refresh()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rule = self._rule
        if not rule:
            return {}
        return {
            "comment": rule.get("comment"),
            "protocol": rule.get("protocol"),
            "external_port": rule.get("wan_port"),
            "internal": (
                f"{rule.get('lan_addr')}:{rule.get('lan_port')}" if rule.get("lan_addr") else None
            ),
            "interface": rule.get("interface"),
            "rule_id": self._rule_id,
        }


class IkuaiMacRuleSwitch(IkuaiEntity, SwitchEntity):
    """一条 MAC 访问控制规则的启用开关。"""

    _attr_translation_key = "mac_rule"

    def __init__(self, coordinator: IkuaiCoordinator, rule_id: str, uid: str) -> None:
        super().__init__(coordinator, security_device(coordinator), f"macrule_{rule_id}")
        self._attr_unique_id = uid
        self._rule_id = str(rule_id)

    @property
    def _rule(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("security", {}).get("rules", {}).get(self._rule_id, {})

    @property
    def name(self) -> str | None:
        rule = self._rule
        return rule.get("tagname") or rule.get("comment") or f"MAC 规则 {self._rule_id}"

    @property
    def is_on(self) -> bool:
        return self._rule.get("enabled") == "yes"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set("yes")

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set("no")

    async def _set(self, enabled: str) -> None:
        await _write(self.coordinator.api.update_mac_rule, int(self._rule_id), {"enabled": enabled})
        await self.coordinator.async_request_refresh()

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        rule = self._rule
        if not rule:
            return {}
        schedule = []
        for item in (rule.get("time") or {}).get("custom", []) or []:
            if item.get("type") == "weekly":
                schedule.append(f"每周 {item.get('weekdays')}")
            else:
                schedule.append(f"{item.get('start_time')}-{item.get('end_time')}")
        return {
            "mac": rule.get("mac"),
            "terminal": rule.get("termname"),
            "comment": rule.get("comment"),
            "schedule": "; ".join(schedule) or "全天",
            "expires": "永久" if not rule.get("expires") else rule.get("expires"),
            "rule_id": self._rule_id,
            "mode": (self.coordinator.data or {}).get("security", {}).get("mode_label"),
        }


class IkuaiLegacySwitch(IkuaiEntity, SwitchEntity):
    """需要账号密码的传统接口开关。"""

    _attr_device_class = SwitchDeviceClass.SWITCH

    _META = {
        "arp_filter": {"icon": "mdi:account-lock", "name": "非绑定 MAC 禁止上网"},
        "stream_control": {"icon": "mdi:network-outline", "name": "智能流控"},
        "upnp": {"icon": "mdi:lan-connect", "name": "UPnP 服务"},
    }

    def __init__(self, coordinator: IkuaiCoordinator, key: str) -> None:
        super().__init__(coordinator, security_device(coordinator), f"legacy_{key}")
        self._key = key
        self._attr_has_entity_name = False
        self._attr_name = self._META[key]["name"]
        self._attr_icon = self._META[key]["icon"]

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.coordinator.legacy is not None
            and self.coordinator.legacy.available
        )

    @property
    def is_on(self) -> bool | None:
        return (self.coordinator.data or {}).get("legacy", {}).get(self._key)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)

    async def _set(self, value: bool) -> None:
        legacy = self.coordinator.legacy
        if legacy is None:
            return
        try:
            if self._key == "arp_filter":
                await legacy.set_arp_filter(value)
                state = await legacy.get_arp_options()
                new_value = state.get("arp_filter") == 1
            elif self._key == "upnp":
                await legacy.set_upnp(value)
                cfg = await legacy.get_upnp_config()
                row = ((cfg or {}).get("data") or [{}])[0]
                new_value = str(row.get("enabled", "")).lower() == "yes"
            else:
                await legacy.set_stream_control(value)
                state = await legacy.get_stream_control()
                new_value = state.get("stream_ctl_mode") == 1
        except IkuaiLegacyError as err:
            raise HomeAssistantError(f"iKuai 操作失败：{err}") from err

        if isinstance(self.coordinator.data, dict):
            self.coordinator.data.setdefault("legacy", {})[self._key] = new_value
        self.async_write_ha_state()
