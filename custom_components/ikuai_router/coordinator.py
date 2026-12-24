"""iKuai Router 数据协调器：一次抓取，统一清洗成实体友好的结构。"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import unquote

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import IkuaiApi, IkuaiAuthError, IkuaiError
from .legacy import IkuaiLegacyAuthError
from .const import (
    CONF_CLIENTS_SCAN_INTERVAL,
    CONF_DISK_THRESHOLD,
    CONF_LOGS_SCAN_INTERVAL,
    CONF_OFFLINE_GRACE,
    CONF_SCAN_INTERVAL,
    CONF_SYSTEM_SCAN_INTERVAL,
    CONF_TRACKERS,
    DEFAULT_CLIENTS_SCAN_INTERVAL,
    DEFAULT_DISK_THRESHOLD,
    DEFAULT_LOGS_SCAN_INTERVAL,
    DEFAULT_OFFLINE_GRACE,
    DEFAULT_SYSTEM_SCAN_INTERVAL,
    DISK_PURPOSE,
    DOMAIN,
    LOGGER,
    MAC_ACL_MODES,
    MIN_TIER_INTERVAL,
)
from .legacy import IkuaiLegacyClient

OFFLINE_NAME_HINT = "未知终端"


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if value in (None, "", "--"):
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _pct_clean(value: Any) -> str | None:
    """还原接口返回里的 URL 转义（如「中兴路由器%20SR7110」），空值归一成 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text or text == "--":
        return None
    if "%" in text:
        text = unquote(text)
    return text or None


def _to_float(value: Any, default: float | None = None) -> float | None:
    try:
        if value in (None, "", "--"):
            return default
        return float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return default


def _kb_to_mb(value: Any) -> float | None:
    try:
        return round(float(value) / 1024, 2)
    except (TypeError, ValueError):
        return None


def _keep_previous(previous: dict[str, Any], key: str, value: Any) -> Any:
    """本轮拿到非空数据就用它；失败/空响应时沿用上一轮缓存，没有缓存才落空 dict。

    与 REST 档 ``_extract`` 的做法一致：单路瞬时失败（限流 / 超时）不清空实体。
    """
    if isinstance(value, dict) and value:
        return value
    return previous.get(key) or {}


def _online_seconds(since: Any, now: datetime) -> int | None:
    """上线时间（路由器给的是本地时间字符串）到现在经过的秒数；解析不了返回 None。"""
    try:
        started = datetime.strptime(str(since), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return max(int((now.replace(tzinfo=None) - started).total_seconds()), 0)


def normalize_mac(mac: str | None) -> str:
    """MAC 统一小写冒号分隔，兼容横杠/点分格式。"""
    if not mac:
        return ""
    return mac.strip().lower().replace("-", ":").replace(".", ":")


def clean_client_name(client: dict[str, Any]) -> str:
    """尽量给终端一个好读的名字（型号 / 主机名带 %20 转义的一并还原）。"""
    for key in ("termname", "comment", "client_model", "hostname"):
        name = _pct_clean(client.get(key))
        if name:
            return name
    mac = normalize_mac(client.get("mac"))
    return f"终端 {mac[-5:].replace(':', '').upper()}" if mac else OFFLINE_NAME_HINT


class IkuaiCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """抓取并清洗全家桶数据。"""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: IkuaiApi,
        legacy: IkuaiLegacyClient | None,
        scan_interval: int,
    ) -> None:
        # 心跳取三档中最快的间隔（各档内部自行判断是否到点采集）。
        # 必须在 super().__init__() 前算好：那时 self.entry 尚未赋值。
        def _tier_secs(key: str, default: int) -> int:
            val = entry.options.get(key) or entry.data.get(key)
            if not val:
                val = entry.options.get(CONF_SCAN_INTERVAL) or scan_interval or default
            return max(int(val), MIN_TIER_INTERVAL)

        heartbeat = min(
            _tier_secs(CONF_SYSTEM_SCAN_INTERVAL, DEFAULT_SYSTEM_SCAN_INTERVAL),
            _tier_secs(CONF_CLIENTS_SCAN_INTERVAL, DEFAULT_CLIENTS_SCAN_INTERVAL),
            _tier_secs(CONF_LOGS_SCAN_INTERVAL, DEFAULT_LOGS_SCAN_INTERVAL),
        )
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.data.get('host', 'router')}",
            update_interval=timedelta(seconds=heartbeat),
        )
        self.entry = entry
        self.api = api
        self.legacy = legacy
        self.gwid: str = entry.entry_id
        self.hub_device_id: str | None = None
        self.hostname: str = "iKuai"
        self.sw_version: str | None = None
        self.hw_version: str | None = None
        self.wifi_supported: bool = False
        self.mac_input: str | None = None  # MAC 输入框（text 实体）当前值
        self._last_seen: dict[str, float] = {}
        # 终端「记忆」：被追踪终端最后一次在线时的名称/IP 等，掉线后仍保持显示，
        # 并持久化到磁盘，HA 重启后不丢（对齐中兴集成的行为）
        self._client_memory: dict[str, dict[str, Any]] = {}
        self._memory_store: Store | None = None
        self._memory_loaded = False
        self._memory_dirty = False
        self._cursors: dict[str, int | None] = {
            "presence": None,
            "system": None,
            "ddns": None,
            "wireless": None,
        }
        self._seen_message_sigs: set[str] = set()
        # 上一次抓到的「已配置 WAN 口」集合，用来检测路由器上加了/删了 WAN
        self._configured_wans: set[str] | None = None
        self._reloading = False
        # 路由器侧设备名（hostname）的同步缓存：变了才写设备注册表
        self._device_name_seen: str | None = None
        # 分档轮询：每档按各自间隔采集，未到间隔复用上次数据（_frag 缓存）
        self._frag: dict[str, dict[str, Any]] = {}
        self._tier_last: dict[str, float] = {}

    # ------------------------------------------------------------------ 分档
    def _opt(self, key: str, default: Any = None) -> Any:
        return self.entry.options.get(key, self.entry.data.get(key, default))

    def _tier_interval(self, key: str, default: int) -> int:
        val = self._opt(key)
        if not val:
            val = self._opt(CONF_SCAN_INTERVAL) or default
        return max(int(val), MIN_TIER_INTERVAL)

    @property
    def system_interval(self) -> int:
        """system 档（系统/网口/安全/备份/磁盘等慢变数据）刷新间隔。"""
        return self._tier_interval(CONF_SYSTEM_SCAN_INTERVAL, DEFAULT_SYSTEM_SCAN_INTERVAL)

    @property
    def clients_interval(self) -> int:
        """clients 档（终端/流量/DHCP）刷新间隔。"""
        return self._tier_interval(CONF_CLIENTS_SCAN_INTERVAL, DEFAULT_CLIENTS_SCAN_INTERVAL)

    @property
    def logs_interval(self) -> int:
        """logs 档（日志/事件）刷新间隔。"""
        return self._tier_interval(CONF_LOGS_SCAN_INTERVAL, DEFAULT_LOGS_SCAN_INTERVAL)

    def _sync_device_name(self) -> None:
        """路由器侧改名后同步配置条目名；主设备名固定「系统概览」不动。"""
        if not self.hostname or self.hostname == self._device_name_seen or not self.hub_device_id:
            return
        self._device_name_seen = self.hostname
        entry = self.entry
        # 条目名跟随爱快设备名称（「中枢」分组标题用它）；只更新自动命名，尊重用户自定
        if entry.title in ("iKuai", "系统概览") and entry.title != self.hostname:
            self.hass.config_entries.async_update_entry(entry, title=self.hostname)

    def _tier_due(self, tier: str, interval: int) -> bool:
        now = time.monotonic()
        last = self._tier_last.get(tier)
        if last is None or now - last >= interval:
            self._tier_last[tier] = now
            return True
        return False

    # ------------------------------------------------------------------ 抓取
    async def _async_update_data(self) -> dict[str, Any]:
        if not self._memory_loaded:
            self._memory_loaded = True
            self._client_memory = await self._async_load_memory()

        auth_error: Exception | None = None

        def _extract(
            items: list[Any], names: list[str], cached: dict[str, Any]
        ) -> dict[str, Any]:
            """把 gather 结果拆成 {name: dict}，顺手收集凭据失效。

            某路失败返回空 dict；与缓存合并时，空值不覆盖缓存，避免单路瞬时
            失败把整档清空。
            """
            nonlocal auth_error
            out: dict[str, Any] = {}
            for name, item in zip(names, items):
                if isinstance(item, Exception):
                    if isinstance(item, (IkuaiAuthError, IkuaiLegacyAuthError)):
                        auth_error = item
                        LOGGER.warning("iKuai 登录凭据失效: %s", item)
                    else:
                        LOGGER.debug("接口 %s 抓取失败: %s", name, item)
                    out[name] = {}
                else:
                    out[name] = _as_dict(item)
            return {k: (v if v else cached.get(k, v)) for k, v in out.items()}

        # 各档缓存的深拷贝：未到间隔的档复用上次数据
        frag = {
            k: (dict(v) if isinstance(v, dict) else v)
            for k, v in self._frag.items()
        }
        try:
            # ---- system 档（系统/网口/安全/备份/磁盘等慢变数据）----
            if self._tier_due("system", self.system_interval):
                res = await asyncio.gather(
                    self.api.get_system(),
                    self.api.get_interfaces(),
                    self.api.get_wireless(),
                    self.api.get_ipv6_traffic(),
                    self.api.get_mac_mode(),
                    self.api.get_mac_rules(),
                    self.api.get_backup(),
                    self.api.get_upgrade(),
                    self.api.get_upgrade_status(),
                    self.api.get_disks(),
                    return_exceptions=True,
                )
                frag["system"] = _extract(
                    res,
                    (
                        "sys", "iface", "wifi", "v6", "mac_mode", "mac_rules",
                        "backup", "upgrade", "upgrade_status", "disks",
                    ),
                    frag.get("system", {}),
                )

                # ---- 密码档扩展（V4 能力）：全局流量/网口链路/告警/测速 ----
                if self.legacy is not None and self.legacy.available:
                    (
                        lan_res, warn_res, spd_res,
                        flow_res, term_res, dhcp6_res,
                        hw_res, extras_res, home_res, check_res,
                    ) = await asyncio.gather(
                        self.legacy.get_lan_overview(),
                        self.legacy.get_warnings(),
                        self.legacy.get_speedtest(),
                        self.legacy.get_app_flow(),
                        self.legacy.get_terminal_stats(),
                        self.legacy.get_dhcp6_leases(),
                        self.legacy.get_hardware_info(),
                        # 逐端点沿用上一轮结果：dnat 等单路被限流时不清空，
                        # 端口映射开关实体也就不会被误判为"规则已删除"
                        self.legacy.get_v4_extras(frag["system"].get("extras")),
                        self.legacy.get_homepage(self._configured_wans),
                        self.legacy.get_syscheck(),
                        return_exceptions=True,
                    )
                    for name, val in (
                        ("lan", lan_res), ("warnings", warn_res), ("speedtest", spd_res),
                        ("app_flow", flow_res), ("terminal_stats", term_res),
                        ("dhcp6", dhcp6_res), ("hardware", hw_res),
                        ("syscheck", check_res),
                    ):
                        if isinstance(val, IkuaiLegacyAuthError):
                            # 凭据失效：让整轮抛 ConfigEntryAuthFailed 拉起重新认证
                            raise IkuaiAuthError(str(val)) from val
                        frag["system"][name] = _keep_previous(frag["system"], name, val)
                    if isinstance(extras_res, IkuaiLegacyAuthError):
                        raise IkuaiAuthError(str(extras_res)) from extras_res
                    frag["system"]["extras"] = _keep_previous(frag["system"], "extras", extras_res)
                    if isinstance(home_res, IkuaiLegacyAuthError):
                        raise IkuaiAuthError(str(home_res)) from home_res
                    if isinstance(home_res, Exception):
                        # homepage 整体失败要让排查时留痕（数据沿用上一轮）
                        LOGGER.warning("iKuai homepage 聚合接口失败: %r", home_res)
                    frag["system"]["homepage"] = _keep_previous(frag["system"], "homepage", home_res)

            # ---- clients 档（终端/流量/DHCP/在线记录）----
            if self._tier_due("clients", self.clients_interval):
                res = await asyncio.gather(
                    self.api.get_clients(),
                    self.api.get_traffic_summary(),
                    self.api.get_dhcp_static(),
                    self.api.get_presence_log(),
                    return_exceptions=True,
                )
                frag["clients"] = _extract(
                    res,
                    ("clients", "traffic", "dhcp", "presence"),
                    frag.get("clients", {}),
                )

            # ---- logs 档（日志/事件）----
            if self._tier_due("logs", self.logs_interval):
                res = await asyncio.gather(
                    self.api.get_message_center(),
                    self.api.get_system_log(),
                    self.api.get_ddns_log(),
                    self.api.get_wireless_log(),
                    return_exceptions=True,
                )
                frag["logs"] = _extract(
                    res,
                    ("msg", "system_log", "ddns", "wifi_log"),
                    frag.get("logs", {}),
                )
        except IkuaiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except IkuaiError as err:
            raise UpdateFailed(str(err)) from err

        # 只要有一路报「凭据失效」，整轮数据都不可信：抛 ConfigEntryAuthFailed
        # 让 HA 自动弹出重新认证，而不是每轮刷 warn 日志继续拿空数据
        if auth_error is not None:
            raise ConfigEntryAuthFailed(str(auth_error)) from auth_error

        system = frag.get("system", {})
        clients = frag.get("clients", {})
        logs = frag.get("logs", {})
        sys_res = system.get("sys", {})
        iface_res = system.get("iface", {})
        wifi_res = system.get("wifi", {})
        v6_res = system.get("v6", {})
        mac_mode_res = system.get("mac_mode", {})
        mac_rules_res = system.get("mac_rules", {})
        backup_res = system.get("backup", {})
        upgrade_res = system.get("upgrade", {})
        upgrade_status_res = system.get("upgrade_status", {})
        disks_res = system.get("disks", {})
        clients_res = clients.get("clients", {})
        traffic_res = clients.get("traffic", {})
        dhcp_res = clients.get("dhcp", {})
        presence_res = clients.get("presence", {})
        msg_res = logs.get("msg", {})
        system_log_res = logs.get("system_log", {})
        ddns_res = logs.get("ddns", {})
        wifi_log_res = logs.get("wifi_log", {})

        if not sys_res:
            raise UpdateFailed("无法读取系统信息，请检查网络连通性与登录凭据")

        data: dict[str, Any] = {
            "system": self._parse_system(sys_res, iface_res, v6_res, wifi_res),
            "interfaces": {},
            "wan": {"online": 0, "total": 0},
            "clients": {},
            "clients_online": {},
            "traffic": self._parse_traffic(traffic_res),
            "security": self._parse_security(mac_mode_res, mac_rules_res),
            "maintenance": self._parse_maintenance(upgrade_res, upgrade_status_res),
            "backup": self._parse_backup(backup_res),
            "disks": self._parse_disks(disks_res),
            "dhcp": self._parse_dhcp(dhcp_res),
            "events": self._parse_events(
                msg_res, presence_res, system_log_res, ddns_res, wifi_log_res
            ),
            "legacy": {"arp_filter": None, "stream_control": None},
            # 密码档扩展（V4 能力，老固件/令牌档为空 dict，实体安全降级）
            "global_stream": {},
            "ports": {},
            "warnings": {"total": 0, "levels": {}, "bind_status": None},
            "speedtest": {},
            # 第一梯队 V4 扩展（老固件/令牌档为空，实体安全降级）
            "app_flow": {},
            "terminal_stats": {},
            "dhcp6": {},
            # Web 4.0 增值端点（老固件/令牌档为空，实体安全降级）
            "hardware": {},
            "extras": {},
            "homepage": {},
            "syscheck": {},
        }

        data["interfaces"] = self._parse_interfaces(iface_res, v6_res)
        wan_lines = {k: v for k, v in data["interfaces"].items() if v.get("is_wan")}
        data["wan"] = {
            "online": sum(1 for v in wan_lines.values() if v.get("connected")),
            "total": len(wan_lines),
        }
        data["configured_wans"] = self._configured_wans_now(iface_res)

        # 密码档扩展数据的清洗（未采集/老固件时安全回落）
        lan_overview = system.get("lan") or {}
        data["global_stream"] = (
            lan_overview.get("stream") if isinstance(lan_overview.get("stream"), dict) else {}
        )
        data["ports"] = (
            lan_overview.get("ether_info")
            if isinstance(lan_overview.get("ether_info"), dict)
            else {}
        )
        warn_raw = system.get("warnings") or {}
        warn_rows = [r for r in warn_raw.get("level_total", []) if isinstance(r, dict)]
        data["warnings"] = {
            "total": sum(int(r.get("count") or 0) for r in warn_rows),
            "levels": {str(r.get("level")): r.get("count") for r in warn_rows},
            "bind_status": warn_raw.get("bind_status"),
        }
        spd_raw = system.get("speedtest") or {}
        recent = spd_raw.get("recent_data") if isinstance(spd_raw, dict) else None
        data["speedtest"] = recent if isinstance(recent, dict) else {}

        # V4 扩展：应用流量/终端统计/IPv6 租约，原样留给实体解析
        data["app_flow"] = system.get("app_flow") or {}
        data["terminal_stats"] = system.get("terminal_stats") or {}
        data["dhcp6"] = system.get("dhcp6") or {}

        # Web 4.0 增值端点：硬件信息 + 批量 extras，原样留给实体解析
        hw = system.get("hardware") or {}
        data["hardware"] = (hw.get("hardwareinfo") if isinstance(hw, dict) else None) or {}
        data["extras"] = system.get("extras") or {}
        # Web 首页大盘（homepage）：sysstat/terminal/app_flow 等原样留给实体解析
        data["homepage"] = system.get("homepage") or {}
        # 路由体检明细（iksyscheck），综合健康分同源
        data["syscheck"] = system.get("syscheck") or {}

        online_map = self._parse_clients(clients_res)
        self._add_offline_events(data, online_map)
        data["clients_online"] = online_map
        data["clients"] = self._apply_tracker_grace(online_map)
        await self._async_save_memory()

        if self.legacy is not None and self.legacy.available:
            data["legacy"] = await self._fetch_legacy()

        self._check_wan_set_changed(data)

        # 全部成功才落缓存，失败时 HA 保留上一轮完整数据
        self._frag = frag
        return data

    def _check_wan_set_changed(self, data: dict[str, Any]) -> None:
        """路由器上新加/删掉 WAN 口时自动重载条目，让实体跟着出现或消失。

        判断依据是 iface_check（配置探测），不是在线状态：
        wan2 哪怕临时断线，配置还在就不会触发重载。
        """
        current = set(data.get("configured_wans") or ())
        if self._configured_wans is None or self._reloading:
            self._configured_wans = current
            return
        if current == self._configured_wans:
            return
        LOGGER.info(
            "iKuai WAN 口配置变化: %s → %s，自动重载集成",
            sorted(self._configured_wans),
            sorted(current),
        )
        self._configured_wans = current
        self._reloading = True
        self.entry.async_create_task(
            self.hass, self._reload_entry(), "ikuai_wan_set_reload"
        )

    async def _reload_entry(self) -> None:
        try:
            await asyncio.sleep(2)  # 等本轮刷新收尾，避免在更新任务里重载自己
            await self.hass.config_entries.async_reload(self.entry.entry_id)
        except Exception:  # noqa: BLE001
            LOGGER.exception("iKuai WAN 口变化自动重载失败")
        finally:
            self._reloading = False

    # ------------------------------------------------------------- 各段解析
    def _parse_system(
        self,
        sys_res: dict[str, Any],
        iface_res: dict[str, Any],
        v6_res: dict[str, Any],
        wifi_res: dict[str, Any],
    ) -> dict[str, Any]:
        sysinfo = _as_dict(sys_res.get("sysinfo"))
        verinfo = _as_dict(sysinfo.get("verinfo"))
        memory = _as_dict(sysinfo.get("memory"))
        users = _as_dict(sysinfo.get("online_user"))
        stream = _as_dict(sysinfo.get("stream"))
        disk = _as_dict(sysinfo.get("disk"))

        self.gwid = str(sysinfo.get("gwid") or self.gwid)
        self.hostname = sysinfo.get("hostname") or "iKuai"
        self._sync_device_name()
        self.sw_version = verinfo.get("version") or verinfo.get("verstring") or None
        self.hw_version = verinfo.get("arch") or None

        # cpu 是逐核占用列表（真机实测 ["3.00%", "3.00%"]）：整体占用取各核平均，
        # 只看第 0 核会在单核忙时虚高、其它核忙时漏报
        cpu_list = [v for v in (_to_float(x) for x in _as_list(sysinfo.get("cpu"))) if v is not None]
        cpu_load = round(sum(cpu_list) / len(cpu_list), 2) if cpu_list else None
        temp_list = _as_list(sysinfo.get("cputemp"))
        temperature = _to_float(temp_list[0]) if temp_list else None

        # WAN IPv4 汇总（多拨 / 多 WAN）
        wan_ips: list[str] = []
        for item in _as_list(iface_res.get("iface_check")):
            if not isinstance(item, dict):
                continue
            ip = item.get("ip_addr")
            if ip and ip not in ("--", "0.0.0.0") and str(item.get("result", "")).lower() in (
                "success",
                "ok",
                "1",
            ):
                wan_ips.append(str(ip))

        # IPv6 汇总
        v6 = {"up": 0, "down": 0, "total_up": 0, "total_down": 0, "conn": 0}
        for item in _as_list(v6_res.get("data")):
            if not isinstance(item, dict):
                continue
            v6["up"] += _to_int(item.get("upload"))
            v6["down"] += _to_int(item.get("download"))
            v6["total_up"] += _to_int(item.get("total_upload"))
            v6["total_down"] += _to_int(item.get("total_download"))
            v6["conn"] += _to_int(item.get("conn"))

        ap_status = _as_dict(_as_dict(wifi_res).get("ap_status"))
        clt_status = _as_dict(_as_dict(wifi_res).get("clt_status"))
        self.wifi_supported = _to_int(ap_status.get("ap_count")) > 0

        return {
            "cpu_load": cpu_load,
            "cpu_cores": len(cpu_list),
            "cpu_per_core": cpu_list,
            "freq": _as_list(sysinfo.get("freq")),
            "memory_usage": _to_float(memory.get("used")),
            "memory_detail": {
                k: _kb_to_mb(memory.get(k)) for k in ("total", "available", "free", "cached", "buffers")
            },
            "uptime": _to_int(sysinfo.get("uptime")),
            "temperature": temperature,
            "verinfo": verinfo,
            "ver_string": verinfo.get("verstring"),
            "boot_time": _to_int(sysinfo.get("boot_time")),
            "wan_ip": wan_ips[0] if wan_ips else None,
            "wan_ip_list": wan_ips,
            "online_users": _to_int(users.get("count")),
            "online_user_detail": {
                "wired": _to_int(users.get("count_wired")),
                "wireless": _to_int(users.get("count_wireless")),
                "24g": _to_int(users.get("count_2g")),
                "5g": _to_int(users.get("count_5g")),
            },
            "connection_count": _to_int(stream.get("connect_num")),
            "connect_detail": {
                "tcp": _to_int(stream.get("tcp_connect_num")),
                "udp": _to_int(stream.get("udp_connect_num")),
                "icmp": _to_int(stream.get("icmp_connect_num")),
                "ipv6": v6["conn"],
            },
            "upload": _to_int(stream.get("upload")),
            "download": _to_int(stream.get("download")),
            "total_up": _to_int(stream.get("total_up")),
            "total_down": _to_int(stream.get("total_down")),
            "v6_stats": {
                "upload_speed": round(v6["up"] / 1024 / 1024, 3),
                "download_speed": round(v6["down"] / 1024 / 1024, 3),
                "total_upload": round(v6["total_up"] / 1_000_000_000, 2),
                "total_download": round(v6["total_down"] / 1_000_000_000, 2),
                "conn": v6["conn"],
            },
            "ap_online": _to_int(ap_status.get("ap_online")),
            "wireless_detail": {
                "ap_total": _to_int(ap_status.get("ap_count")),
                "ap_offline": _to_int(ap_status.get("ap_offline")),
                "clients_24g": _to_int(clt_status.get("clt_count_2g")),
                "clients_5g": _to_int(clt_status.get("clt_count_5g")),
                "clients_active": _to_int(clt_status.get("clt_active")),
            },
            "log_disk": {
                "partition": disk.get("partition"),
                "total": _to_int(disk.get("total_size")),
                "used": _to_int(disk.get("used_size")),
                "available": _to_int(disk.get("available_size")),
                "use_percent": _to_float(disk.get("use_percent")),
            },
        }

    def _parse_interfaces(self, iface_res: dict[str, Any], v6_res: dict[str, Any]) -> dict[str, Any]:
        checks = {
            item.get("interface"): item
            for item in _as_list(iface_res.get("iface_check"))
            if isinstance(item, dict)
        }
        v6_map = {
            item.get("interface"): item
            for item in _as_list(v6_res.get("data"))
            if isinstance(item, dict)
        }
        children: dict[str, list[dict[str, Any]]] = {}
        for check in checks.values():
            children.setdefault(str(check.get("parent_interface")), []).append(check)

        parsed: dict[str, Any] = {}
        for item in _as_list(iface_res.get("iface_stream")):
            if not isinstance(item, dict):
                continue
            name = str(item.get("interface") or "")
            if not name:
                continue
            check = checks.get(name)
            v6 = v6_map.get(name)

            if check is not None:
                connected = str(check.get("result", "")).lower() in ("success", "ok", "1")
                is_wan = True
            elif name.startswith("wan"):
                siblings = children.get(name, [])
                connected = any(
                    str(c.get("result", "")).lower() in ("success", "ok", "1") for c in siblings
                )
                is_wan = True
            else:
                connected = True
                is_wan = False

            parsed[name] = {
                "name": name,
                "comment": item.get("comment") or (check or {}).get("comment") or "",
                "ip": None if item.get("ip_addr") in ("--", None) else item.get("ip_addr"),
                "upload": _to_int(item.get("upload")),
                "download": _to_int(item.get("download")),
                "total_up": _to_int(item.get("total_up")),
                "total_down": _to_int(item.get("total_down")),
                "connect_num": _to_int(item.get("connect_num")),
                "updropped": _to_int(item.get("updropped")),
                "downdropped": _to_int(item.get("downdropped")),
                "connected": connected,
                "is_wan": is_wan,
                "protocol": (check or {}).get("internet"),
                "gateway": (check or {}).get("gateway"),
                "connect_since": (check or {}).get("updatetime"),
                "auto_switch": (check or {}).get("auto_switch"),
                "errmsg": (check or {}).get("errmsg"),
                "parent": (check or {}).get("parent_interface"),
                "has_v6": isinstance(v6, dict),
                "v6_upload": _to_int((v6 or {}).get("upload")),
                "v6_download": _to_int((v6 or {}).get("download")),
                "v6_total_up": _to_int((v6 or {}).get("total_upload")),
                "v6_total_down": _to_int((v6 or {}).get("total_download")),
                "v6_conn": _to_int((v6 or {}).get("conn")),
            }

        # 实时流里没出现、但配置探测里有的 WAN 口（比如刚断线）：补一条空记录，
        # 保证实体不因断线闪没
        for name, check in checks.items():
            name = str(name or "")
            if not name.startswith("wan") or name in parsed:
                continue
            # 注意用新变量名：这里若复用 children 会把外层的 dict 覆盖成 list，
            # 第二个离线 WAN 再 .get() 就抛 AttributeError，整轮刷新失败
            subs = children.get(name, [])
            connected = str((check or {}).get("result", "")).lower() in ("success", "ok", "1") or any(
                str(c.get("result", "")).lower() in ("success", "ok", "1") for c in subs
            )
            parsed[name] = {
                "name": name,
                "comment": (check or {}).get("comment") or "",
                "ip": None,
                "upload": 0,
                "download": 0,
                "total_up": 0,
                "total_down": 0,
                "connect_num": 0,
                "updropped": 0,
                "downdropped": 0,
                "connected": connected,
                "is_wan": True,
                "protocol": (check or {}).get("internet"),
                "gateway": (check or {}).get("gateway"),
                "connect_since": (check or {}).get("updatetime"),
                "auto_switch": (check or {}).get("auto_switch"),
                "errmsg": (check or {}).get("errmsg"),
                "parent": (check or {}).get("parent_interface"),
                "has_v6": False,
                "v6_upload": 0,
                "v6_download": 0,
                "v6_total_up": 0,
                "v6_total_down": 0,
                "v6_conn": 0,
            }
        return parsed

    def _configured_wans_now(self, iface_res: dict[str, Any]) -> list[str]:
        """从配置探测结果里取「路由器上实际配置了哪些 WAN 口」。

        iface_check 有条目，或它是某条配置的父接口，就算配置存在。
        """
        names: set[str] = set()
        for item in _as_list(iface_res.get("iface_check")):
            if not isinstance(item, dict):
                continue
            name = str(item.get("interface") or "")
            if name.startswith("wan"):
                names.add(name)
            parent = str(item.get("parent_interface") or "")
            if parent.startswith("wan"):
                names.add(parent)
        return sorted(names)

    def _parse_clients(self, clients_res: dict[str, Any]) -> dict[str, Any]:
        online: dict[str, Any] = {}
        for item in _as_list(clients_res.get("data")):
            if not isinstance(item, dict):
                continue
            mac = normalize_mac(item.get("mac"))
            if not mac:
                continue
            online[mac] = {
                "mac": mac,
                "name": clean_client_name(item),
                "ip": item.get("ip_addr"),
                "upload": _to_int(item.get("upload")),
                "download": _to_int(item.get("download")),
                "total_up": _to_int(item.get("total_up")),
                "total_down": _to_int(item.get("total_down")),
                "connect_num": _to_int(item.get("connect_num")),
                "vendor": item.get("client_vendor"),
                "client_type": item.get("client_type"),
                "comment": item.get("comment"),
                "apmac": item.get("apmac"),
                "ssid": item.get("ssid"),
                "signal": _to_int(item.get("signal")),
                "interface": item.get("interface"),
                "online_since": item.get("uptime"),
                "username": item.get("username"),
                # 终端型号 / 主机名（接口返回 %20 转义，统一还原成空格）
                "client_model": _pct_clean(item.get("client_model")),
                "hostname": _pct_clean(item.get("hostname")),
                # 上级设备（接入的交换机 / AP），路由器只给 MAC 时也原样展示
                "uplink": (item.get("uplink_addr") or "").strip() or None,
                "uplink_dev": _pct_clean(item.get("uplink_dev")),
            }
        return online

    def _add_offline_events(self, data: dict[str, Any], online_map: dict[str, Any]) -> None:
        """把本轮从在线名单里消失的终端补成下线事件。

        经典接口的终端日志只在上线时新增记录（logout_time 对在线终端也会每分钟刷新），
        下线没有记录可查，只能拿上一轮的在线名单做对比。令牌档的日志自带下线记录，不走这里。
        """
        if self.legacy is None:
            return
        previous = (self.data or {}).get("clients_online", {}) if isinstance(self.data, dict) else {}
        if not previous or not online_map:
            # 没有上一轮名单，或本轮名单为空（多半是接口没返回完整数据）：不下结论
            return
        now = dt_util.now()
        for mac, client in previous.items():
            if mac in online_map or not isinstance(client, dict):
                continue
            data["events"]["presence"].append(
                {
                    # id 只用于事件实体去重，同一条终端再次下线时必须是新的 id
                    "id": f"offline-{mac}-{int(now.timestamp())}",
                    "offline": True,
                    "mac": mac,
                    "ip_addr": client.get("ip"),
                    "termname": client.get("name"),
                    "client_type": client.get("client_type"),
                    "client_vendor": client.get("vendor"),
                    "online_time": _online_seconds(client.get("online_since"), now),
                    "date_time": now.strftime("%Y-%m-%d %H:%M:%S"),
                }
            )

    def _trackers(self) -> dict[str, Any]:
        trackers = self.entry.options.get(CONF_TRACKERS) or self.entry.data.get(CONF_TRACKERS) or {}
        return trackers if isinstance(trackers, dict) else {}

    def _apply_tracker_grace(self, online_map: dict[str, Any]) -> dict[str, Any]:
        """只保留需要"关注"的终端，并按宽限期延后离线判断。"""
        trackers = self._trackers()
        if not trackers:
            return {}

        grace = _to_int(
            self.entry.options.get(CONF_OFFLINE_GRACE, DEFAULT_OFFLINE_GRACE), DEFAULT_OFFLINE_GRACE
        ) * 60
        now = time.monotonic()
        previous = self.data.get("clients", {}) if isinstance(self.data, dict) else {}
        result: dict[str, Any] = {}

        for mac_raw, conf in trackers.items():
            mac = normalize_mac(mac_raw)
            if not mac:
                continue
            if mac in online_map:
                self._last_seen[mac] = now
                client = dict(online_map[mac])
                # 只记稳定字段，避免速率/在线时长每轮变化导致频繁写盘
                mem_entry = {
                    k: online_map[mac].get(k)
                    for k in ("name", "ip", "vendor", "client_type", "interface")
                }
                if isinstance(conf, dict) and conf.get("name"):
                    client["name"] = conf["name"]
                    mem_entry["name"] = conf["name"]
                if self._client_memory.get(mac) != mem_entry:
                    self._client_memory[mac] = mem_entry
                    self._memory_dirty = True
                result[mac] = client
                continue

            last_seen = self._last_seen.get(mac, 0)
            if last_seen and now - last_seen < grace:
                cached = previous.get(mac)
                if cached:
                    cached = dict(cached)
                    cached["upload"] = 0
                    cached["download"] = 0
                    cached["offline_buffering"] = True
                    # grace 是「宽限期内仍算在线」的唯一依据；tracker / 在线二元传感器读它
                    cached["grace"] = True
                    result[mac] = cached
                continue

            # 宽限期已过：用「记忆」补一条离线记录，名称/IP 不丢。
            # 这条记录不带 grace，实体在线状态仍是离线（clients_online 里没有）。
            mem = self._client_memory.get(mac)
            if mem:
                stub = dict(mem)
                for k in ("upload", "download", "total_up", "total_down"):
                    stub[k] = 0
                stub["offline_buffering"] = True
                result[mac] = stub
        return result

    async def _async_load_memory(self) -> dict[str, dict[str, Any]]:
        self._memory_store = Store(
            self.hass, 1, f"{DOMAIN}_client_memory_{self.entry.entry_id}"
        )
        try:
            saved = await self._memory_store.async_load()
        except Exception as err:  # 读取失败不阻塞更新，等同冷启动
            LOGGER.debug("读取终端记忆失败: %s", err)
            return {}
        return saved if isinstance(saved, dict) else {}

    async def _async_save_memory(self) -> None:
        if not self._memory_dirty:
            return
        self._memory_dirty = False
        slim = {
            mac: {k: c.get(k) for k in ("name", "ip", "vendor", "client_type", "interface")}
            for mac, c in self._client_memory.items()
        }
        try:
            await self._memory_store.async_save(slim)
        except Exception as err:
            LOGGER.debug("保存终端记忆失败: %s", err)

    @property
    def known_client_names(self) -> dict[str, str]:
        """在线 + 记忆里的终端名称（MAC -> 名称），供配置流程做名称解析。"""
        names: dict[str, str] = {}
        online = (self.data or {}).get("clients_online", {}) if isinstance(self.data, dict) else {}
        for mac, c in online.items():
            if isinstance(c, dict) and c.get("name"):
                names[mac] = c["name"]
        for mac, c in self._client_memory.items():
            if c.get("name"):
                names.setdefault(mac, c["name"])
        return names

    def _parse_traffic(self, traffic_res: dict[str, Any]) -> dict[str, Any]:
        items = []
        for item in _as_list(traffic_res.get("terminal")):
            if not isinstance(item, dict):
                continue
            items.append(
                {
                    "mac": normalize_mac(item.get("mac")),
                    "ip": item.get("ip_addr"),
                    "name": item.get("comment") or item.get("username") or item.get("mac"),
                    "total_mb": round(_to_int(item.get("sum_total")) / 1024 / 1024, 2),
                    "up_mb": round(_to_int(item.get("sum_total_up")) / 1024 / 1024, 2),
                    "down_mb": round(_to_int(item.get("sum_total_down")) / 1024 / 1024, 2),
                }
            )
        items.sort(key=lambda x: x["total_mb"], reverse=True)
        return {
            "total_mb": round(_to_int(traffic_res.get("terminal_total_flow")) / 1024 / 1024, 2),
            "client_count": _to_int(traffic_res.get("terminal_total")),
            "ranking": items[:10],
            "top_name": items[0]["name"] if items else None,
            "top_mb": items[0]["total_mb"] if items else None,
        }

    def _parse_security(self, mode_res: dict[str, Any], rules_res: dict[str, Any]) -> dict[str, Any]:
        mode = _to_int(mode_res.get("acl_mac"))
        rules = {}
        for item in _as_list(rules_res.get("data")):
            if isinstance(item, dict) and item.get("id") is not None:
                rules[str(item["id"])] = item
        return {
            "mode": mode,
            "mode_label": MAC_ACL_MODES.get(mode, "blacklist"),
            "rules": rules,
        }

    def _parse_maintenance(self, upgrade_res: dict[str, Any], status_res: dict[str, Any]) -> dict[str, Any]:
        info = _as_dict(upgrade_res.get("data"))
        status = _as_dict(status_res.get("auto_upgrade"))
        current = info.get("system_ver")
        latest = info.get("new_system_ver")
        code = _to_int(status.get("status"))
        message = status.get("status_msg") or ""

        if code != 0:
            state = message or "正在升级…"
        elif latest and current and latest != current:
            state = f"发现新版本 {latest}"
        else:
            state = "已是最新版本"

        return {
            "state": state,
            "new_version_available": bool(latest and current and latest != current),
            "detail": {
                "current_version": current,
                "latest_version": latest,
                "version_type": info.get("version_type"),
                "build_date": info.get("build_date"),
                "update_content": info.get("update_content"),
                "libproto_ver": info.get("libproto_ver"),
                "libaudit_ver": info.get("libaudit_ver"),
                "libdomain_ver": info.get("libdomain_ver"),
                "new_libproto_ver": info.get("new_libproto_ver"),
                "new_libaudit_ver": info.get("new_libaudit_ver"),
                "new_libdomain_ver": info.get("new_libdomain_ver"),
                "upgrade_status": code,
                "upgrade_message": message,
            },
        }

    def _parse_backup(self, backup_res: dict[str, Any]) -> dict[str, Any]:
        entries = [i for i in _as_list(backup_res.get("backup_info")) if isinstance(i, dict)]
        if not entries:
            return {}
        latest = max(entries, key=lambda x: _to_int(x.get("timestamp")))
        return {
            "filename": latest.get("filename"),
            "version": latest.get("version"),
            "size": _to_int(latest.get("filesize")),
            "timestamp": _to_int(latest.get("timestamp")),
            "count": len(entries),
        }

    def _parse_disks(self, disks_res: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for disk in _as_list(disks_res.get("data")):
            if not isinstance(disk, dict):
                continue
            disk_id = str(disk.get("disk"))
            total_bytes = 0
            used_bytes = 0
            partitions = []
            for part in _as_list(disk.get("partition")):
                mounted = _as_dict(part.get("mounted"))
                part_total = _to_int(mounted.get("mt_total"))
                part_used = _to_int(mounted.get("mt_used"))
                if part_total > 0:
                    total_bytes += part_total
                    used_bytes += part_used
                partitions.append(
                    {
                        "name": part.get("name"),
                        "mount": mounted.get("mt_name"),
                        "usage": mounted.get("mt_uses"),
                        "purpose": DISK_PURPOSE.get(str(mounted.get("mt_purpose")), "未知"),
                    }
                )
            result[disk_id] = {
                "id": disk_id,
                "model": disk.get("model") or disk_id,
                "type": disk.get("type"),
                "system": disk.get("system") == 1 or disk.get("system") is True,
                "size": _to_int(disk.get("size")),
                "total": total_bytes,
                "used": used_bytes,
                "usage": round(used_bytes / total_bytes * 100, 1) if total_bytes else 0,
                "partitions": partitions,
            }
        return result

    def _parse_dhcp(self, dhcp_res: dict[str, Any]) -> dict[str, Any]:
        items = []
        for item in _as_list(dhcp_res.get("static_data")):
            if not isinstance(item, dict):
                continue
            items.append(
                {
                    "mac": normalize_mac(item.get("mac")),
                    "ip": item.get("ip_addr"),
                    "comment": item.get("comment"),
                    "enabled": item.get("enabled"),
                }
            )
        return {"total": _to_int(dhcp_res.get("static_total"), len(items)), "items": items}

    def _next_events(self, key: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """按 id 游标取增量；冷启动只记游标、不触发历史事件。"""
        items = _as_list(payload.get("data"))
        if not items:
            return []
        current_max = _to_int(items[0].get("id"))
        cursor = self._cursors.get(key)
        if cursor is None:
            self._cursors[key] = current_max
            return []
        new_items = [i for i in items if isinstance(i, dict) and _to_int(i.get("id")) > cursor]
        if new_items:
            self._cursors[key] = max(_to_int(i.get("id")) for i in new_items)
        return sorted(new_items, key=lambda x: _to_int(x.get("id")))

    def _parse_events(
        self,
        msg_res: dict[str, Any],
        presence_res: dict[str, Any],
        system_res: dict[str, Any],
        ddns_res: dict[str, Any],
        wireless_res: dict[str, Any],
    ) -> dict[str, Any]:
        messages = []
        cold_start = not self._seen_message_sigs
        for item in _as_list(msg_res.get("data")):
            if not isinstance(item, dict):
                continue
            sig = "|".join(str(item.get(k)) for k in ("type", "title", "detail"))
            if sig in self._seen_message_sigs:
                continue
            self._seen_message_sigs.add(sig)
            if not cold_start:
                messages.append(item)
        if len(self._seen_message_sigs) > 300:
            self._seen_message_sigs = set(list(self._seen_message_sigs)[-150:])

        return {
            "presence": self._next_events("presence", presence_res),
            "system": self._next_events("system", system_res),
            "ddns": self._next_events("ddns", ddns_res),
            "wireless": self._next_events("wireless", wireless_res),
            "messages": messages,
        }

    async def _fetch_legacy(self) -> dict[str, Any]:
        """传统接口只取两个开关状态，失败不影响主流程。

        凭据失效（会话过期 / 未登录）要抛 ConfigEntryAuthFailed 触发 HA
        重新认证，不能和其它异常一起吞成 None，否则用户改了密码后只会
        看到两个开关变灰，永远不会被提示重新登录。
        """
        assert self.legacy is not None
        arp, stream, upnp = await asyncio.gather(
            self.legacy.get_arp_options(),
            self.legacy.get_stream_control(),
            self.legacy.get_upnp_config(),
            return_exceptions=True,
        )
        for item in (arp, stream, upnp):
            if isinstance(item, IkuaiLegacyAuthError):
                raise ConfigEntryAuthFailed(f"iKuai 传统接口凭据失效: {item}") from item
        upnp_row = (
            ((upnp.get("data") or [{}])[0] if isinstance(upnp, dict) else {}) or {}
        )
        # 单路瞬时失败时沿用上一轮状态，避免三个开关闪成 unknown
        previous = (self.data or {}).get("legacy") or {}

        def _state(key: str, value: Any) -> Any:
            return previous.get(key) if value is None else value

        legacy_state = {
            "arp_filter": _state(
                "arp_filter",
                None if isinstance(arp, Exception) or not arp
                else _to_int(arp.get("arp_filter")) == 1,
            ),
            "stream_control": _state(
                "stream_control",
                None if isinstance(stream, Exception) or not stream
                else _to_int(stream.get("stream_ctl_mode")) == 1,
            ),
            # IkuaiLegacySwitch 以 _key="upnp" 读取，键名保持一致
            "upnp": _state(
                "upnp",
                None if isinstance(upnp, Exception) or not upnp
                else str(upnp_row.get("enabled", "")).lower() == "yes",
            ),
        }
        return legacy_state

    # ------------------------------------------------------------------ 辅助
    @property
    def disk_alert(self) -> bool:
        percent = (self.data or {}).get("system", {}).get("log_disk", {}).get("use_percent")
        threshold = _to_int(
            self.entry.options.get(CONF_DISK_THRESHOLD, DEFAULT_DISK_THRESHOLD), DEFAULT_DISK_THRESHOLD
        )
        return percent is not None and percent >= threshold

    def wan_lines(self) -> dict[str, Any]:
        interfaces = (self.data or {}).get("interfaces", {})
        return {k: v for k, v in interfaces.items() if v.get("is_wan")}

    def client_by_mac(self, mac: str) -> dict[str, Any]:
        mac = normalize_mac(mac)
        clients = (self.data or {}).get("clients_online", {})
        return clients.get(mac, {})
