"""iKuai Router 按钮平台。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import IkuaiError, IkuaiPermissionError
from .const import LOGGER, MODE_BLACKLIST
from .coordinator import IkuaiCoordinator, normalize_mac
from .entity import (
    IkuaiEntity,
    device_for_key,
    main_device,
    security_device,
)
from .legacy import IkuaiLegacyError
from .services import BLOCK_COMMENT, BLOCK_TAG_PREFIX, block_tagname
from .text import _parse_macs


async def _write(func: Any, *args: Any) -> Any:
    """按钮触发的写操作统一报错：路由器拒绝或网络失败抛 HomeAssistantError。"""
    try:
        return await func(*args)
    except (IkuaiError, IkuaiLegacyError) as err:
        raise HomeAssistantError(f"操作未生效：{err}") from err


@dataclass(frozen=True, kw_only=True)
class IkuaiButtonDescription(ButtonEntityDescription):
    """按钮描述。"""

    action: str
    needs_legacy: bool = False
    notify: str = ""


BUTTONS: Final = (
    IkuaiButtonDescription(
        key="reboot",
        translation_key="reboot",
        icon="mdi:restart",
        device_class=ButtonDeviceClass.RESTART,
        action="reboot",
        notify="已提交重启请求，路由器将在约 1 分钟后重启。",
    ),
    IkuaiButtonDescription(
        key="check_upgrade",
        translation_key="check_upgrade",
        icon="mdi:cloud-search",
        action="check_upgrade",
        notify="已开始检测固件更新。",
    ),
    IkuaiButtonDescription(
        key="backup",
        translation_key="backup",
        icon="mdi:database-export",
        action="backup",
        notify="已开始备份配置。",
    ),
    IkuaiButtonDescription(
        key="start_upgrade",
        translation_key="start_upgrade",
        icon="mdi:cloud-download",
        action="start_upgrade",
        notify="已开始固件升级，请勿断电。",
    ),
    IkuaiButtonDescription(
        # 线路测速（V4）：对上次测过的口/全部 WAN 发起测速，结果由
        # speedtest_download 传感器回读。needs_legacy：仅密码档可用。
        key="speedtest",
        translation_key="speedtest",
        icon="mdi:speedometer",
        needs_legacy=True,
        action="speedtest",
        notify="已发起线路测速，完成后结果将更新到测速传感器。",
    ),
    IkuaiButtonDescription(
        # 路由体检（扩展服务-工具箱-路由体检）：等价 Web「快速体检」，
        # 约 30 秒后出分，综合健康分传感器随之更新。
        key="syscheck",
        translation_key="syscheck",
        icon="mdi:stethoscope",
        needs_legacy=True,
        action="syscheck",
        notify="已发起路由体检，约 30 秒后出分，综合健康分将自动更新。",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: IkuaiCoordinator = entry.runtime_data
    entities = []
    for desc in BUTTONS:
        if desc.needs_legacy and coordinator.legacy is None:
            continue
        entities.append(IkuaiButton(coordinator, desc))
    entities.extend([IkuaiMacActionButton(coordinator, True), IkuaiMacActionButton(coordinator, False)])
    async_add_entities(entities)

    # 清理旧版唤醒按钮：功能已移除，注册表残留一并删除
    registry = er.async_get(hass)
    for entity in list(er.async_entries_for_config_entry(registry, entry.entry_id)):
        if entity.domain == "button" and (entity.unique_id or "").startswith(
            f"{coordinator.gwid}_wake_"
        ):
            registry.async_remove(entity.entity_id)

    # 每个已配置的 WAN 口一个「重拨」按钮，跟随路由器配置增删
    added_wan: set[str] = set()

    @callback
    def _sync_wan_buttons() -> None:
        if coordinator.legacy is None:
            return
        wans = set(coordinator.data.get("configured_wans") or ())
        valid = {f"{coordinator.gwid}_reconnect_{name}" for name in wans}

        new_entities = []
        for name in sorted(wans):
            uid = f"{coordinator.gwid}_reconnect_{name}"
            if uid in added_wan:
                continue
            new_entities.append(IkuaiWanReconnectButton(coordinator, name, uid))
            added_wan.add(uid)
        if new_entities:
            async_add_entities(new_entities, True)

        registry = er.async_get(hass)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if entity.domain != "button":
                continue
            uid = entity.unique_id or ""
            # 旧版静态「重拨 WAN1」按钮（btn_reconnect_wan）已由动态按钮取代
            stale = uid == f"{coordinator.gwid}_btn_reconnect_wan"
            if not stale and (
                not uid.startswith(f"{coordinator.gwid}_reconnect_") or uid in valid
            ):
                continue
            registry.async_remove(entity.entity_id)
            added_wan.discard(uid)

    _sync_wan_buttons()
    entry.async_on_unload(coordinator.async_add_listener(_sync_wan_buttons))


class IkuaiButton(IkuaiEntity, ButtonEntity):
    """执行一次性动作。"""

    entity_description: IkuaiButtonDescription

    def __init__(self, coordinator: IkuaiCoordinator, desc: IkuaiButtonDescription) -> None:
        # Web 4.0 分组：测速→扩展服务，重拨→网络配置，其余系统管理
        super().__init__(coordinator, device_for_key(coordinator, desc.key, "maintenance"), f"btn_{desc.key}")
        self.entity_description = desc

    async def async_press(self) -> None:
        action = self.entity_description.action
        api = self.coordinator.api
        try:
            if action == "reboot":
                await self._reboot()
            elif action == "check_upgrade":
                await api.check_upgrade()
            elif action == "backup":
                await api.trigger_backup()
            elif action == "start_upgrade":
                await api.start_upgrade()
            elif action == "speedtest":
                await self._start_speedtest()
            elif action == "syscheck":
                await self._start_syscheck()
        except IkuaiPermissionError as err:
            # 令牌是有效的，只是路由器那边没给这个账号开权限，别当成"令牌失效"吓人
            LOGGER.warning("iKuai 按钮 %s 被路由器拒绝（权限不足）: %s", action, err)
            if action == "check_upgrade":
                # 芯片不给触发云端检测，就把路由器已知的固件信息刷一遍，
                # "固件状态 / 最新版本" 传感器照样能反映结果
                await self.coordinator.async_request_refresh()
                return
            if action in ("backup", "start_upgrade"):
                self.hass.async_create_task(self._delayed_refresh())
            raise HomeAssistantError(
                "该操作被路由器拒绝：当前令牌没有这项权限。"
                "请到路由器「系统设置 → 账户设置」给对应账号放开权限。"
            ) from err
        except Exception as err:  # noqa: BLE001
            LOGGER.error("iKuai 按钮 %s 执行失败: %s", action, err)
            raise HomeAssistantError(f"操作失败：{err}") from err

        if self.entity_description.notify:
            await self._notify(self.entity_description.notify)

        if action in ("check_upgrade", "backup", "start_upgrade", "speedtest"):
            self.hass.async_create_task(self._delayed_refresh())

    async def _start_syscheck(self) -> None:
        """发起路由体检：立即刷一次（体检中），出分后再刷一次（约 30 秒）。"""
        legacy = self.coordinator.legacy
        assert legacy is not None
        await legacy.start_syscheck()
        self.hass.async_create_task(self._delayed_refresh())
        self.hass.async_create_task(self._delayed_refresh(30))

    async def _start_speedtest(self) -> None:
        """发起线路测速：优先挑有 IP、非异常的 WAN 口，避免落到坏口。"""
        legacy = self.coordinator.legacy
        assert legacy is not None
        spd = self.coordinator.data.get("speedtest") or {}
        # 上次测速详情里每个 WAN 口带 ip/status，只挑真正能上网的口：
        #   status='-4' 是接口异常、ip 为空的是未插线；测这些口永远出不了结果。
        rows = spd.get("data") if isinstance(spd, dict) else None
        healthy: list[str] = []
        if isinstance(rows, dict):
            for name, row in rows.items():
                if not isinstance(row, dict):
                    continue
                ip = str(row.get("ip") or "").strip()
                if ip and ip != "0.0.0.0" and str(row.get("status") or "") != "-4":
                    healthy.append(name)
        if not healthy:
            # 没有测速详情时回退到已配置 WAN 口
            healthy = sorted(self.coordinator.data.get("configured_wans") or ())
        target = ",".join(healthy)
        if not target:
            raise HomeAssistantError("未找到可用的 WAN 口，无法发起测速")
        LOGGER.debug("iKuai 线路测速目标 WAN 口: %s", target)
        await legacy.async_speedtest_start(target)

    async def _notify(self, message: str) -> None:
        """尽量弹一个持久通知；部分环境未启用该功能时静默跳过。"""
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "iKuai Router",
                    "message": message,
                    "notification_id": f"ikuai_router_{self.entity_description.action}",
                },
                blocking=False,
            )
        except Exception:  # noqa: BLE001
            LOGGER.debug("持久通知不可用，已跳过: %s", message)

    async def _reboot(self) -> None:
        """用一次性重启计划实现"立刻重启"（OpenAPI 无直接重启接口）。"""
        api = self.coordinator.api
        # 按 HA 配置的时区算"一分钟后"：路由器按自己的本地时间执行重启计划，
        # 写死 Asia/Shanghai 会让非东八区用户的重启落在错误的时间点
        now = dt_util.now() + timedelta(minutes=1)
        await api.add_reboot_schedule(
            {
                "enabled": "yes",
                "event": "reboot",
                "strategy": "one",
                "cycle_time": now.strftime("%Y-%m-%d"),
                "time": now.strftime("%H:%M"),
                "tagname": "HA_Reboot",
                # comment 不能带中文/空格，爱快 reboots 接口会报 Invalid characters
                "comment": "",
            }
        )

    async def _delayed_refresh(self, delay: float = 3) -> None:
        await asyncio.sleep(delay)
        await self.coordinator.async_request_refresh()


class IkuaiMacActionButton(IkuaiEntity, ButtonEntity):
    """拉黑 / 删除 MAC 输入框里的终端（黑名单模式，复用服务的规则格式）。"""

    def __init__(self, coordinator: IkuaiCoordinator, block: bool) -> None:
        super().__init__(coordinator, security_device(coordinator), "mac_block" if block else "mac_unblock")
        self._block = block
        self._attr_translation_key = "mac_block" if block else "mac_unblock"
        self._attr_icon = "mdi:shield-off-outline" if block else "mdi:shield-check-outline"
        self._attr_entity_category = EntityCategory.CONFIG

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        macs = _parse_macs(self.coordinator.mac_input)
        rules = (self.coordinator.data or {}).get("security", {}).get("rules", {})
        blocked = [
            normalize_mac(rule.get("mac"))
            for rule in rules.values()
            if str(rule.get("tagname") or "").startswith(BLOCK_TAG_PREFIX)
        ]
        attrs: dict[str, Any] = {"input_macs": macs or None, "blocked_by_ha": sorted(set(blocked)) or None}
        if not self._block:
            attrs["mode"] = (self.coordinator.data or {}).get("security", {}).get("mode_label")
        return attrs

    async def async_press(self) -> None:
        macs = _parse_macs(self.coordinator.mac_input)
        if not macs:
            raise ServiceValidationError("MAC 输入框是空的，先填一个 MAC（支持逗号分隔多个）")
        security = (self.coordinator.data or {}).get("security", {})
        if self._block:
            if security.get("mode") != MODE_BLACKLIST:
                raise ServiceValidationError(
                    "当前路由器是白名单模式，拉黑在白名单下会变成放行。"
                    "请先在「策略中心 - 全局访问控制模式」里切换为黑名单。"
                )
            for mac in macs:
                await _write(
                    self.coordinator.api.add_mac_rule,
                    {
                        "mac": mac,
                        "enabled": "yes",
                        "tagname": block_tagname(mac),
                        "comment": BLOCK_COMMENT,
                        "expires": 0,
                        "strategy": "day",
                        "cycle_time": "all",
                        "time": "00:00-23:59",
                    },
                )
            LOGGER.info("已拉黑 %d 个终端: %s", len(macs), ", ".join(macs))
        else:
            rules = security.get("rules", {})
            for mac in macs:
                removed = 0
                for rule_id, rule in rules.items():
                    if normalize_mac(rule.get("mac")) == mac and str(rule.get("tagname") or "").startswith(BLOCK_TAG_PREFIX):
                        await _write(self.coordinator.api.delete_mac_rule, int(rule_id))
                        removed += 1
                if not removed:
                    LOGGER.warning("%s 没有由本集成添加的封禁规则，跳过", mac)
            LOGGER.info("已解封: %s", ", ".join(macs))
        await self.coordinator.async_request_refresh()


class IkuaiWanReconnectButton(IkuaiEntity, ButtonEntity):
    """对指定 WAN 口发起 PPPoE 重拨（跟随路由器 WAN 配置动态增删）。"""

    def __init__(self, coordinator: IkuaiCoordinator, iface_name: str, uid: str) -> None:
        # 重拨按钮跟随接口实体并入「系统概览」（对齐 Web 首页重拨入口）
        super().__init__(coordinator, main_device(coordinator), f"reconnect_{iface_name}")
        self._attr_unique_id = uid
        self._iface_name = iface_name
        self._attr_translation_key = "reconnect_wan"
        self._attr_translation_placeholders = {"wan": iface_name.upper()}
        self._attr_icon = "mdi:wan"

    @property
    def unique_id(self) -> str | None:
        return self._attr_unique_id

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        iface = (self.coordinator.data or {}).get("interfaces", {}).get(self._iface_name, {})
        return {"interface": self._iface_name, "ip": iface.get("ip"), "connected": iface.get("connected")}

    async def async_press(self) -> None:
        if not self.coordinator.legacy:
            raise ServiceValidationError("重拨需要管理账号密码（密码档），当前是令牌只读模式")
        # wan2 → 2；vwan3、lte1 这类带数字的接口名也按尾号取
        digits = "".join(ch for ch in self._iface_name if ch.isdigit())
        interface_id = int(digits) if digits else 1
        await _write(self.coordinator.legacy.reconnect_wan, interface_id)
        LOGGER.info("已向 %s 发起 PPPoE 重拨", self._iface_name.upper())
