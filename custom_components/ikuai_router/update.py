"""iKuai Router 固件更新平台（原生 update 实体）。

与旧的「检查更新 / 开始升级」按钮和「固件状态」传感器并存：
本实体只提供 HA 原生的更新提醒、更新说明、一键安装与进度显示，
旧实体保持原样，已有自动化不受影响。

数据全部取自 coordinator 已有的 maintenance 段，不新增任何接口请求。
"""
from __future__ import annotations

import re
from typing import Any

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import IkuaiPermissionError
from .const import LOGGER
from .coordinator import IkuaiCoordinator
from .entity import IkuaiEntity, maintenance_device


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """设置固件更新实体。"""
    coordinator: IkuaiCoordinator = entry.runtime_data
    async_add_entities([IkuaiFirmwareUpdate(coordinator)])


class IkuaiFirmwareUpdate(IkuaiEntity, UpdateEntity):
    """爱快固件更新实体：版本检测、更新说明、一键升级与进度。"""

    _attr_translation_key = "firmware_update"
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = (
        UpdateEntityFeature.INSTALL
        | UpdateEntityFeature.PROGRESS
        | UpdateEntityFeature.RELEASE_NOTES
    )

    def __init__(self, coordinator: IkuaiCoordinator) -> None:
        super().__init__(coordinator, maintenance_device(coordinator), "firmware_update")
        # 上一次已告警的失败状态（状态码, 消息），同一失败不随轮询重复打日志
        self._last_failure: tuple[int, str] | None = None

    @property
    def _maintenance(self) -> dict[str, Any]:
        value = self.coordinator.data.get("maintenance")
        return value if isinstance(value, dict) else {}

    @property
    def _detail(self) -> dict[str, Any]:
        value = self._maintenance.get("detail")
        return value if isinstance(value, dict) else {}

    @property
    def _status(self) -> int:
        """升级状态码：0 空闲，1/2 下载/安装中，负数失败。"""
        try:
            return int(self._detail.get("upgrade_status") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def installed_version(self) -> str | None:
        return self._detail.get("current_version")

    @property
    def latest_version(self) -> str | None:
        # 没有新版本时返回已装版本，HA 据此判定「已是最新」
        return self._detail.get("latest_version") or self.installed_version

    @property
    def has_update(self) -> bool:
        return bool(self._maintenance.get("new_version_available"))

    @property
    def in_progress(self) -> bool:
        return self._status in (1, 2)

    @property
    def update_percentage(self) -> int | None:
        # 仅下载阶段（状态 1）状态消息里带百分比；安装阶段固件不报具体进度
        if self._status != 1:
            return None
        message = str(self._detail.get("upgrade_message") or "")
        match = re.search(r"(\d+)\s*%", message)
        return int(match.group(1)) if match else None

    async def async_release_notes(self) -> str | None:
        """固件更新说明，来自路由器 /system/upgrade 的 update_content。"""
        return self._detail.get("update_content") or None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """一键升级：复用现有 start_upgrade 接口，完成后立即刷新状态。"""
        try:
            await self.coordinator.api.start_upgrade()
        except IkuaiPermissionError as err:
            LOGGER.warning("iKuai 固件升级被路由器拒绝（权限不足）: %s", err)
            raise HomeAssistantError(
                "该操作被路由器拒绝：当前令牌没有这项权限。"
                "请到路由器「系统设置 → 账户设置」给对应账号放开权限。"
            ) from err
        except Exception as err:  # noqa: BLE001
            LOGGER.error("iKuai 固件升级失败: %s", err)
            raise HomeAssistantError(f"升级失败：{err}") from err
        await self.coordinator.async_request_refresh()

    def _handle_coordinator_update(self) -> None:
        """升级失败（状态码为负）时记录告警：同一失败状态只记一次，不随每轮刷新刷屏。"""
        status = self._status
        failure = (status, str(self._detail.get("upgrade_message") or "")) if status < 0 else None
        if failure is not None and failure != self._last_failure:
            LOGGER.warning(
                "iKuai 固件升级失败（状态 %s）：%s",
                status,
                failure[1],
            )
        self._last_failure = failure
        super()._handle_coordinator_update()
