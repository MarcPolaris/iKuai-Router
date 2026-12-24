"""iKuai Router 固件更新平台（原生 update 实体）。

与旧的「检查更新 / 开始升级」按钮和「固件状态」传感器并存：
本实体只提供 HA 原生的更新提醒、更新说明、一键安装与进度显示，
旧实体保持原样，已有自动化不受影响。

数据全部取自 coordinator 已有的 maintenance 段，不新增任何接口请求。
"""
from __future__ import annotations

import asyncio
import re
import time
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

from .api import IkuaiError, IkuaiPermissionError
from .const import LOGGER
from .coordinator import IkuaiCoordinator
from .entity import IkuaiEntity, maintenance_device
from .legacy import IkuaiLegacyError

# 等待刷机完成的最长时间：固件下载+写入受网络速度影响大，放宽到 20 分钟
_UPGRADE_TIMEOUT = 20 * 60
# 轮询升级状态的间隔（秒）
_POLL_INTERVAL = 5


def _read_upgrade_status(res: dict[str, Any]) -> tuple[int, str]:
    """从 /system/upgrade:status 返回里取（状态码, 状态消息）。"""
    info = res.get("auto_upgrade") if isinstance(res, dict) else None
    if not isinstance(info, dict):
        return 0, ""
    try:
        code = int(info.get("status") or 0)
    except (TypeError, ValueError):
        code = 0
    return code, str(info.get("status_msg") or "")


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
        """一键升级：触发刷机并等到刷机结束。

        爱快刷完固件不会自动重启，新版本要重启后才生效；
        这里等刷机走完后弹持久通知提醒重启，不擅自重启路由器。
        """
        api = self.coordinator.api
        try:
            await api.start_upgrade()
        except IkuaiPermissionError as err:
            LOGGER.warning("iKuai 固件升级被路由器拒绝（权限不足）: %s", err)
            raise HomeAssistantError(
                "该操作被路由器拒绝：当前令牌没有这项权限。"
                "请到路由器「系统设置 → 账户设置」给对应账号放开权限。"
            ) from err
        except Exception as err:  # noqa: BLE001
            LOGGER.error("iKuai 固件升级失败: %s", err)
            raise HomeAssistantError(f"升级失败：{err}") from err

        # 等刷机走完：状态 1/2 进行中、负数失败、回到 0 结束。
        # 必须先见到过进行中（seen_active）再回到 0 才算完成，
        # 防止升级任务还没被路由器接受时就把"空闲"误判成"完成"。
        deadline = time.monotonic() + _UPGRADE_TIMEOUT
        seen_active = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HomeAssistantError(
                    "等待固件刷入超时（20 分钟）。"
                    "请到路由器后台「系统设置 → 系统升级」确认进度。"
                )
            await asyncio.sleep(_POLL_INTERVAL)
            try:
                res = await api.get_upgrade_status()
            except (IkuaiError, IkuaiLegacyError):
                # 刷机期间接口偶发无响应不算失败，继续等。
                # 两条通道的异常是两个家族，都得接住
                continue
            code, message = _read_upgrade_status(res)
            if code < 0:
                raise HomeAssistantError(
                    f"固件刷入失败（状态 {code}）：{message or '未知原因'}。"
                    "请到路由器后台查看详情后重试。"
                )
            if code in (1, 2):
                seen_active = True
            elif seen_active:
                break

        # REST 客户端的升级信息有 1 小时缓存，刷完后主动失效再刷新；
        # 密码档（legacy）没有缓存，天然读到实时版本
        invalidate = getattr(api, "invalidate", None)
        if invalidate is not None:
            invalidate("/api/v4.0/system/upgrade")
        await self.coordinator.async_request_refresh()

        if self.has_update:
            await self._notify_reboot_needed()
        else:
            LOGGER.info("iKuai 固件升级完成，版本已更新为 %s", self.installed_version)

    async def _notify_reboot_needed(self) -> None:
        """刷机完成后提醒重启生效；部分环境未启用持久通知时静默跳过。"""
        message = (
            f"爱快固件已刷入（{self.installed_version} → {self.latest_version}），"
            "重启路由器后生效。请用「系统管理」里的「重启路由器」按钮，"
            "或到路由器后台手动重启；重启期间全家会断网约 1~2 分钟。"
        )
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "iKuai Router 固件升级",
                    "message": message,
                    "notification_id": "ikuai_router_firmware_update",
                },
                blocking=False,
            )
        except Exception:  # noqa: BLE001
            LOGGER.debug("持久通知不可用，已跳过: %s", message)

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
