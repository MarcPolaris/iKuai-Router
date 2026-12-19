"""iKuai Router 配置流程。"""
from __future__ import annotations

import re
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_HOST, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    IkuaiApiError,
    IkuaiAuthError,
    IkuaiConnectionError,
    async_detect_base_url,
)
from .const import (
    CONF_BASE_URL,
    CONF_CLIENTS_SCAN_INTERVAL,
    CONF_CPU_THRESHOLD,
    CONF_DISK_THRESHOLD,
    CONF_ENABLE_CLIENTS,
    CONF_ENABLE_LEGACY,
    CONF_LEGACY_PASSWORD,
    CONF_LEGACY_USERNAME,
    CONF_LOGS_SCAN_INTERVAL,
    CONF_MEM_THRESHOLD,
    CONF_OFFLINE_GRACE,
    CONF_SYSTEM_SCAN_INTERVAL,
    CONF_TOKEN,
    CONF_TRACKERS,
    CONF_TRACKERS_EXTRA,
    CONF_VERIFY_SSL,
    DEFAULT_CLIENTS_SCAN_INTERVAL,
    DEFAULT_CPU_THRESHOLD,
    DEFAULT_DISK_THRESHOLD,
    DEFAULT_LOGS_SCAN_INTERVAL,
    DEFAULT_MEM_THRESHOLD,
    DEFAULT_OFFLINE_GRACE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SYSTEM_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    MIN_SCAN_INTERVAL,
    MIN_TIER_INTERVAL,
)
from .coordinator import IkuaiCoordinator, normalize_mac
from .legacy import IkuaiLegacyClient, IkuaiLegacyError

TOKEN_HELP = "令牌路径：路由器后台 → 系统设置 → 爱快云/API → 新建令牌（只读）"
PASSWORD_HELP = "推荐填管理账号密码（全功能）；密码和令牌至少填一个"
MAC_RE = re.compile(r"^[0-9a-f]{2}([:-][0-9a-f]{2}){5}$")


async def _probe_legacy(
    session: Any, host: str, username: str, password: str, verify_ssl: bool
) -> tuple[str | None, dict[str, Any], bool]:
    """密码档：逐个协议登录并取 sysinfo，返回 ``(base_url, sysinfo, rejected)``。

    ``rejected`` 表示路由器有应答且明确拒绝了凭据。连不上 / 超时 / 只回了
    HTML 页面时为 False——这种情况该提示检查地址（cannot_connect），而不是
    让用户去改一个本来正确的密码（invalid_auth）。
    """
    rejected = False
    for scheme in ("https", "http"):
        client = IkuaiLegacyClient(
            session, f"{scheme}://{host}", username, password, verify_ssl
        )
        try:
            info = await client.get_system() if await client.async_login() else {}
        except IkuaiLegacyError as err:  # 登录成功但取 sysinfo 时网络失败
            LOGGER.debug("iKuai 校验 %s 时读取系统信息失败: %s", scheme, err)
            info = {}
        rejected = rejected or client.auth_rejected
        sysinfo = info.get("sysinfo", {}) if isinstance(info, dict) else {}
        if sysinfo:
            return f"{scheme}://{host}", sysinfo, rejected
    return None, {}, rejected


class IkuaiRouterConfigFlow(ConfigFlow, domain=DOMAIN):
    """添加路由器。"""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            username = (user_input.get(CONF_LEGACY_USERNAME) or "").strip()
            password = user_input.get(CONF_LEGACY_PASSWORD) or ""
            token = (user_input.get(CONF_TOKEN) or "").strip()
            verify_ssl = bool(user_input.get(CONF_VERIFY_SSL, False))
            session = async_get_clientsession(self.hass, verify_ssl=verify_ssl)

            sysinfo: dict[str, Any] = {}
            base_url: str | None = None

            if username and password:
                # 密码档：直接登录取 sysinfo
                base_url, sysinfo, rejected = await _probe_legacy(
                    session, host, username, password, verify_ssl
                )
                if not base_url:
                    errors["base"] = "invalid_auth" if rejected else "cannot_connect"
            elif token:
                try:
                    base_url, info, _headers = await async_detect_base_url(
                        session, host, token, verify_ssl
                    )
                except IkuaiAuthError:
                    errors["base"] = "invalid_auth"
                except IkuaiConnectionError:
                    errors["base"] = "cannot_connect"
                except IkuaiApiError:
                    errors["base"] = "unsupported_firmware"
                except Exception:  # noqa: BLE001
                    LOGGER.exception("iKuai 配置校验异常")
                    errors["base"] = "unknown"
                else:
                    sysinfo = info.get("sysinfo", {}) if isinstance(info, dict) else {}
            else:
                errors["base"] = "auth_required"

            if not errors:
                assert base_url is not None
                gwid = str(sysinfo.get("gwid") or base_url)
                await self.async_set_unique_id(gwid)
                self._abort_if_unique_id_configured()

                title = sysinfo.get("hostname") or host

                data: dict[str, Any] = {
                    CONF_HOST: host,
                    CONF_BASE_URL: base_url,
                    CONF_VERIFY_SSL: verify_ssl,
                    CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL,
                }
                if username and password:
                    data[CONF_LEGACY_USERNAME] = username
                    data[CONF_LEGACY_PASSWORD] = password
                else:
                    data[CONF_TOKEN] = token

                return self.async_create_entry(title=title, data=data)

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default="192.168.2.1"): str,
                    vol.Optional(CONF_LEGACY_USERNAME, default="admin"): str,
                    vol.Optional(CONF_LEGACY_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_TOKEN): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(CONF_VERIFY_SSL, default=False): bool,
                }
            ),
            errors=errors,
            description_placeholders={
                "password_help": PASSWORD_HELP,
                "token_help": TOKEN_HELP,
            },
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """凭据失效后重新认证：密码档重新填用户名密码，令牌档重新填令牌。"""
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])
        errors: dict[str, str] = {}
        assert entry is not None

        username = entry.options.get(CONF_LEGACY_USERNAME) or entry.data.get(
            CONF_LEGACY_USERNAME
        )
        password_mode = bool(username and (
            entry.options.get(CONF_LEGACY_PASSWORD)
            or entry.data.get(CONF_LEGACY_PASSWORD)
        ))
        verify_ssl = bool(entry.data.get(CONF_VERIFY_SSL, False))
        host = entry.data[CONF_HOST]

        if user_input is not None:
            session = async_get_clientsession(self.hass, verify_ssl=verify_ssl)
            if password_mode:
                new_user = (user_input.get(CONF_LEGACY_USERNAME) or "").strip()
                new_pass = user_input.get(CONF_LEGACY_PASSWORD) or ""
                _base, _sysinfo, rejected = await _probe_legacy(
                    session, host, new_user, new_pass, verify_ssl
                )
                if _base:
                    # data 和 options 都要写：async_setup_entry 与后续读取都是
                    # options 优先，只写 data 会被 options 里的旧密码盖掉，
                    # 重新认证就白做了。options 的其它字段原样保留。
                    self.hass.config_entries.async_update_entry(
                        entry,
                        data={
                            **entry.data,
                            CONF_LEGACY_USERNAME: new_user,
                            CONF_LEGACY_PASSWORD: new_pass,
                        },
                        options={
                            **entry.options,
                            CONF_LEGACY_USERNAME: new_user,
                            CONF_LEGACY_PASSWORD: new_pass,
                        },
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
                errors["base"] = "invalid_auth" if rejected else "cannot_connect"
            else:
                token = (user_input.get(CONF_TOKEN) or "").strip()
                try:
                    base_url, _info, _headers = await async_detect_base_url(
                        session, host, token, verify_ssl
                    )
                except IkuaiAuthError:
                    errors["base"] = "invalid_auth"
                except (IkuaiConnectionError, IkuaiApiError):
                    errors["base"] = "cannot_connect"
                else:
                    self.hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, CONF_TOKEN: token, CONF_BASE_URL: base_url},
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")

        if password_mode:
            data_schema = vol.Schema(
                {
                    vol.Required(
                        CONF_LEGACY_USERNAME, default=username
                    ): str,
                    vol.Required(CONF_LEGACY_PASSWORD): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                }
            )
        else:
            data_schema = vol.Schema(
                {
                    vol.Required(CONF_TOKEN): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    )
                }
            )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=data_schema,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """重新配置已有条目：路由器换 IP / 改账号密码，不必删掉重建。"""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        # 凭据以 options 优先（与 __init__.py 的读取顺序一致），保证表单里
        # 预填的就是当前真正生效的值
        current_username = entry.options.get(CONF_LEGACY_USERNAME) or entry.data.get(
            CONF_LEGACY_USERNAME, ""
        )
        current_password = entry.options.get(CONF_LEGACY_PASSWORD) or entry.data.get(
            CONF_LEGACY_PASSWORD, ""
        )
        current_token = entry.data.get(CONF_TOKEN, "")
        current_verify_ssl = bool(entry.data.get(CONF_VERIFY_SSL, False))

        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            username = (user_input.get(CONF_LEGACY_USERNAME) or "").strip()
            password = user_input.get(CONF_LEGACY_PASSWORD) or ""
            token = (user_input.get(CONF_TOKEN) or "").strip()
            verify_ssl = bool(user_input.get(CONF_VERIFY_SSL, False))
            session = async_get_clientsession(self.hass, verify_ssl=verify_ssl)

            base_url: str | None = None

            if username and password:
                # 密码档：逐个协议尝试登录，成功即以该协议作为新的 base_url
                base_url, _sysinfo, rejected = await _probe_legacy(
                    session, host, username, password, verify_ssl
                )
                if not base_url:
                    errors["base"] = "invalid_auth" if rejected else "cannot_connect"
            elif token:
                try:
                    base_url, _info, _headers = await async_detect_base_url(
                        session, host, token, verify_ssl
                    )
                except IkuaiAuthError:
                    errors["base"] = "invalid_auth"
                except IkuaiConnectionError:
                    errors["base"] = "cannot_connect"
                except IkuaiApiError:
                    errors["base"] = "unsupported_firmware"
                except Exception:  # noqa: BLE001
                    LOGGER.exception("iKuai 重新配置校验异常")
                    errors["base"] = "unknown"
            else:
                errors["base"] = "auth_required"

            if not errors:
                assert base_url is not None
                new_data: dict[str, Any] = {
                    **entry.data,
                    CONF_HOST: host,
                    CONF_BASE_URL: base_url,
                    CONF_VERIFY_SSL: verify_ssl,
                }
                new_options: dict[str, Any] = {**entry.options}
                if username and password:
                    # 密码档：凭据同时写 data 和 options。__init__.py 里
                    # options 优先，只写 data 会被 options 里的旧密码盖掉。
                    new_data[CONF_LEGACY_USERNAME] = username
                    new_data[CONF_LEGACY_PASSWORD] = password
                    new_data.pop(CONF_TOKEN, None)
                    new_options[CONF_LEGACY_USERNAME] = username
                    new_options[CONF_LEGACY_PASSWORD] = password
                else:
                    # 令牌档：两边旧的账号密码都要清掉，否则 __init__.py
                    # 仍会按密码档登录，新令牌不生效。
                    new_data[CONF_TOKEN] = token
                    new_data.pop(CONF_LEGACY_USERNAME, None)
                    new_data.pop(CONF_LEGACY_PASSWORD, None)
                    new_options.pop(CONF_LEGACY_USERNAME, None)
                    new_options.pop(CONF_LEGACY_PASSWORD, None)

                # 同一台路由器的 gwid 不变，unique_id 不动；这里不能调用
                # _abort_if_unique_id_configured —— 它会把当前条目自己当成重复。
                return self.async_update_reload_and_abort(
                    entry,
                    data=new_data,
                    options=new_options,
                )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_HOST, default=entry.data.get(CONF_HOST, "192.168.2.1")
                    ): str,
                    vol.Optional(
                        CONF_LEGACY_USERNAME, default=current_username
                    ): str,
                    vol.Optional(
                        CONF_LEGACY_PASSWORD, default=current_password
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(
                        CONF_TOKEN, default=current_token
                    ): selector.TextSelector(
                        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                    ),
                    vol.Optional(
                        CONF_VERIFY_SSL, default=current_verify_ssl
                    ): bool,
                }
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return IkuaiOptionsFlow()


class IkuaiOptionsFlow(OptionsFlow):
    """集成选项。"""

    async def _resolve_extra_trackers(
        self, coordinator: IkuaiCoordinator | None, raw: str
    ) -> dict[str, str]:
        """把手填的「设备名 / MAC」解析成 ``{mac: 名称}``。

        路由器上没在线的终端（例如关机的手机）没法出现在下拉框里，
        这里允许直接写设备名或 MAC，靠终端上线历史翻译成 MAC。
        """
        tokens = [t for t in re.split(r"[,，;；\s]+", raw or "") if t.strip()]
        if not tokens:
            return {}

        directory: dict[str, str] = {}
        if coordinator is not None:
            directory = await coordinator.api.get_terminal_directory()
            for mac, name in coordinator.known_client_names.items():
                if name:
                    directory.setdefault(mac, name)
        by_name = {name: mac for mac, name in directory.items()}

        resolved: dict[str, str] = {}
        unknown: list[str] = []
        for token in tokens:
            token = token.strip()
            mac = normalize_mac(token)
            if MAC_RE.match(mac):
                resolved[mac] = directory.get(mac) or ""
                continue
            found = by_name.get(token) or ""
            if not found:
                for name, candidate in by_name.items():
                    if token in name:
                        found = candidate
                        break
            if found:
                resolved[found] = directory.get(found) or token
            else:
                unknown.append(token)
        if unknown:
            raise ValueError("、".join(unknown))
        return resolved

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        coordinator = getattr(entry, "runtime_data", None)
        errors: dict[str, str] = {}

        # 分档间隔当前生效值（与 coordinator._tier_secs 同一回落链：
        # 分档设置 > 主轮询间隔 > 档位默认），用于预填输入框
        def _tier_default(key: str, default: int) -> int:
            val = entry.options.get(key) or entry.data.get(key)
            if not val:
                val = (
                    entry.options.get(CONF_SCAN_INTERVAL)
                    or entry.data.get(CONF_SCAN_INTERVAL)
                    or default
                )
            return max(int(val), MIN_TIER_INTERVAL)

        tier_defaults = {
            CONF_SYSTEM_SCAN_INTERVAL: _tier_default(CONF_SYSTEM_SCAN_INTERVAL, DEFAULT_SYSTEM_SCAN_INTERVAL),
            CONF_CLIENTS_SCAN_INTERVAL: _tier_default(CONF_CLIENTS_SCAN_INTERVAL, DEFAULT_CLIENTS_SCAN_INTERVAL),
            CONF_LOGS_SCAN_INTERVAL: _tier_default(CONF_LOGS_SCAN_INTERVAL, DEFAULT_LOGS_SCAN_INTERVAL),
        }

        online: dict[str, str] = {}
        if coordinator is not None and coordinator.data:
            for mac, client in coordinator.data.get("clients_online", {}).items():
                online[mac] = f"{client.get('name')} ({client.get('ip') or '—'})"

        current_trackers = entry.options.get(CONF_TRACKERS) or entry.data.get(CONF_TRACKERS) or {}
        options_list = [
            selector.SelectOptionDict(value=mac, label=label) for mac, label in online.items()
        ]
        # 保留已配置但当前不在线的终端，避免打开选项时被清空
        for mac, conf in current_trackers.items():
            mac = normalize_mac(mac)
            if mac not in online:
                name = conf.get("name") if isinstance(conf, dict) else None
                options_list.append(
                    selector.SelectOptionDict(value=mac, label=f"{name or mac}（离线）")
                )

        if user_input is not None:
            enable_legacy = bool(user_input.get(CONF_ENABLE_LEGACY))
            username = (user_input.get(CONF_LEGACY_USERNAME) or "").strip()
            password = user_input.get(CONF_LEGACY_PASSWORD) or ""
            if enable_legacy and username and password:
                session = async_get_clientsession(self.hass)
                client = IkuaiLegacyClient(
                    session,
                    entry.data.get(CONF_BASE_URL, ""),
                    username,
                    password,
                    bool(entry.data.get(CONF_VERIFY_SSL, False)),
                )
                if not await client.async_login():
                    # 路由器明确拒绝才是账号密码问题；连不上时提示检查网络
                    errors["base"] = "legacy_auth" if client.auth_rejected else "cannot_connect"
            elif enable_legacy:
                errors["base"] = "legacy_required"

            if not errors:
                selected = [normalize_mac(m) for m in user_input.get(CONF_TRACKERS, [])]
                trackers = {
                    mac: ({"name": current_trackers.get(mac, {}).get("name")} if isinstance(current_trackers.get(mac), dict) else {})
                    for mac in selected
                }
                try:
                    extra = await self._resolve_extra_trackers(
                        coordinator, user_input.get(CONF_TRACKERS_EXTRA, "")
                    )
                except ValueError as err:
                    errors["base"] = "tracker_not_found"
                    LOGGER.warning("以下终端无法识别：%s", err)
                else:
                    for mac, name in extra.items():
                        trackers.setdefault(mac, {"name": name or None})
                    return self.async_create_entry(
                        data={
                            CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                            CONF_SYSTEM_SCAN_INTERVAL: int(user_input[CONF_SYSTEM_SCAN_INTERVAL]),
                            CONF_CLIENTS_SCAN_INTERVAL: int(user_input[CONF_CLIENTS_SCAN_INTERVAL]),
                            CONF_LOGS_SCAN_INTERVAL: int(user_input[CONF_LOGS_SCAN_INTERVAL]),
                            CONF_TRACKERS: trackers,
                            CONF_ENABLE_CLIENTS: bool(user_input.get(CONF_ENABLE_CLIENTS)),
                            CONF_OFFLINE_GRACE: int(user_input[CONF_OFFLINE_GRACE]),
                            CONF_CPU_THRESHOLD: int(user_input[CONF_CPU_THRESHOLD]),
                            CONF_MEM_THRESHOLD: int(user_input[CONF_MEM_THRESHOLD]),
                            CONF_DISK_THRESHOLD: int(user_input[CONF_DISK_THRESHOLD]),
                            CONF_ENABLE_LEGACY: enable_legacy,
                            CONF_LEGACY_USERNAME: username if enable_legacy else "",
                            CONF_LEGACY_PASSWORD: password if enable_legacy else "",
                        }
                    )

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_TRACKERS, default=list(current_trackers.keys())
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=options_list,
                        multiple=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_TRACKERS_EXTRA, default=""): str,
                vol.Optional(
                    CONF_ENABLE_CLIENTS,
                    default=bool(entry.options.get(CONF_ENABLE_CLIENTS, False)),
                ): bool,
                vol.Optional(
                    CONF_OFFLINE_GRACE,
                    default=int(entry.options.get(CONF_OFFLINE_GRACE, DEFAULT_OFFLINE_GRACE)),
                ): vol.All(int, vol.Range(min=0, max=60)),
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=entry.options.get(
                        CONF_SCAN_INTERVAL, entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                    ),
                ): vol.All(int, vol.Range(min=MIN_SCAN_INTERVAL, max=300)),
                vol.Optional(
                    CONF_SYSTEM_SCAN_INTERVAL,
                    default=tier_defaults[CONF_SYSTEM_SCAN_INTERVAL],
                ): vol.All(int, vol.Range(min=MIN_TIER_INTERVAL, max=600)),
                vol.Optional(
                    CONF_CLIENTS_SCAN_INTERVAL,
                    default=tier_defaults[CONF_CLIENTS_SCAN_INTERVAL],
                ): vol.All(int, vol.Range(min=MIN_TIER_INTERVAL, max=600)),
                vol.Optional(
                    CONF_LOGS_SCAN_INTERVAL,
                    default=tier_defaults[CONF_LOGS_SCAN_INTERVAL],
                ): vol.All(int, vol.Range(min=MIN_TIER_INTERVAL, max=600)),
                vol.Optional(
                    CONF_CPU_THRESHOLD,
                    default=int(entry.options.get(CONF_CPU_THRESHOLD, DEFAULT_CPU_THRESHOLD)),
                ): vol.All(int, vol.Range(min=30, max=100)),
                vol.Optional(
                    CONF_MEM_THRESHOLD,
                    default=int(entry.options.get(CONF_MEM_THRESHOLD, DEFAULT_MEM_THRESHOLD)),
                ): vol.All(int, vol.Range(min=30, max=100)),
                vol.Optional(
                    CONF_DISK_THRESHOLD,
                    default=int(entry.options.get(CONF_DISK_THRESHOLD, DEFAULT_DISK_THRESHOLD)),
                ): vol.All(int, vol.Range(min=50, max=100)),
                vol.Optional(
                    CONF_ENABLE_LEGACY,
                    default=bool(entry.options.get(CONF_ENABLE_LEGACY, False)),
                ): bool,
                vol.Optional(
                    CONF_LEGACY_USERNAME, default=entry.options.get(CONF_LEGACY_USERNAME, "")
                ): str,
                vol.Optional(
                    CONF_LEGACY_PASSWORD, default=entry.options.get(CONF_LEGACY_PASSWORD, "")
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
                ),
            }
        )

        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
            description_placeholders={"count": str(len(online))},
        )
