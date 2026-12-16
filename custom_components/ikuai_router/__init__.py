"""iKuai Router 集成入口。"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    IkuaiApi,
    IkuaiAuthError,
    IkuaiConnectionError,
    async_detect_base_url,
)
from .const import (
    CONF_BASE_URL,
    CONF_LEGACY_PASSWORD,
    CONF_LEGACY_USERNAME,
    CONF_TOKEN,
    CONF_VERIFY_SSL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    PLATFORMS,
)
from .coordinator import IkuaiCoordinator
from .legacy import IkuaiLegacyClient
from .services import async_setup_services, async_unload_services

IkuaiConfigEntry = ConfigEntry[IkuaiCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: IkuaiConfigEntry) -> bool:
    """建立 API / 协调器并转发各平台。

    两档认证：
    - 填了管理账号密码 → 经典接口客户端作为主通道（读 + 写，全功能）
    - 只填令牌 → OpenAPI REST 客户端（只读，兼容旧配置）
    """
    host = entry.data[CONF_HOST]
    token = entry.data.get(CONF_TOKEN, "")
    verify_ssl = bool(entry.data.get(CONF_VERIFY_SSL, False))
    session = async_get_clientsession(hass, verify_ssl=verify_ssl)

    username = entry.options.get(CONF_LEGACY_USERNAME) or entry.data.get(CONF_LEGACY_USERNAME)
    password = entry.options.get(CONF_LEGACY_PASSWORD) or entry.data.get(CONF_LEGACY_PASSWORD)
    password_mode = bool(username and password)

    base_url = entry.data.get(CONF_BASE_URL)
    if not base_url:
        if password_mode:
            base_url = f"https://{host}"
        else:
            try:
                base_url, _info, _headers = await async_detect_base_url(
                    session, host, token, verify_ssl
                )
            except IkuaiAuthError as err:
                raise ConfigEntryAuthFailed(f"令牌无效: {err}") from err
            except IkuaiConnectionError as err:
                raise ConfigEntryNotReady(f"无法连接路由器: {err}") from err

    legacy: IkuaiLegacyClient | None = None
    if password_mode:
        legacy = IkuaiLegacyClient(session, base_url, username, password, verify_ssl)
        if not await legacy.async_login():
            # 被明确拒绝（有响应但没有 sess_key）才是凭据问题，走重新认证；
            # 连不上/超时仍然是 ConfigEntryNotReady，由 HA 退避重试
            if legacy.auth_rejected:
                raise ConfigEntryAuthFailed("iKuai 管理账号被拒绝，请重新输入用户名密码")
            raise ConfigEntryNotReady("iKuai 管理账号登录失败，请检查用户名密码")

    rest_api: IkuaiApi | None = None
    if token:
        rest_api = IkuaiApi(session, base_url, token, verify_ssl)

    # 密码档：legacy 客户端就是全功能主通道；令牌档：REST 为主
    api = legacy if legacy is not None else rest_api
    assert api is not None, "至少需要管理密码或 OpenAPI 令牌之一"

    scan_interval = int(
        entry.options.get(CONF_SCAN_INTERVAL)
        or entry.data.get(CONF_SCAN_INTERVAL)
        or DEFAULT_SCAN_INTERVAL
    )

    coordinator = IkuaiCoordinator(hass, entry, api, legacy, scan_interval)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # 先落地主设备：子设备需要用 via_device_id 关联（via_device 已弃用）
    # 设备名取爱快「系统概览/基本设置」的设备名称（hostname，coordinator 首轮刷新已取到），
    # 取不到时回退 iKuai；不带固件版本——版本号会让实体 ID 变成 xxxxx_4_0_315_xxx
    device_name = coordinator.hostname or "iKuai"
    device_registry = dr.async_get(hass)
    hub_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, coordinator.gwid)},
        name=device_name,
        manufacturer="iKuai",
        model="iKuai Router",
        sw_version=coordinator.sw_version,
        hw_version=coordinator.hw_version,
        configuration_url=api.base_url,
    )
    if hub_device.name_by_user is None and hub_device.name != device_name:
        device_registry.async_update_device(hub_device.id, name=device_name)
    coordinator.hub_device_id = hub_device.id

    # 配置条目标题跟随设备名（Companion App 的「中枢」分组用它做标题）；用户自定过名则不动
    if entry.title in ("iKuai", "系统概览") and entry.title != device_name:
        hass.config_entries.async_update_entry(entry, title=device_name)

    await async_setup_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # 分组合并升级：删掉已无实体的旧「存储」「网络与终端」子设备空壳。
    # 只按精确 identifier 匹配、且确认该设备下没有任何实体，避免误删。
    entity_registry = er.async_get(hass)
    used_device_ids = {
        ent.device_id
        for ent in er.async_entries_for_config_entry(entity_registry, entry.entry_id)
        if ent.device_id
    }
    gwid = coordinator.gwid
    for device in list(dr.async_entries_for_config_entry(device_registry, entry.entry_id)):
        if device.id in used_device_ids:
            continue
        ids = device.identifiers
        is_obsolete = any(
            ident[0] == DOMAIN
            and (ident[1].startswith(f"{gwid}_disk_") or ident[1] == f"{gwid}_network")
            for ident in ids
        )
        if is_obsolete:
            device_registry.async_remove_device(device.id)
            LOGGER.info("已清理空设备: %s", device.name)

    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: IkuaiConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: IkuaiConfigEntry) -> bool:
    """卸载平台，并在没有其他实例时注销服务。"""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        remaining = [
            other
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id and getattr(other, "runtime_data", None) is not None
        ]
        if not remaining:
            await async_unload_services(hass)
    return unloaded
