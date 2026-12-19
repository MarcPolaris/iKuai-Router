"""iKuai 经典接口（/Action/call）客户端。

两档认证里的「密码档」：只要在集成里填了路由器管理账号密码，
全部数据与控制都走这里——权限比 OpenAPI 令牌（只读）完整得多：

- 监控读取（sysinfo / 终端 / 接口 / IPv6 / 消息 / 上下线历史…）
- 配置读写（MAC 访问控制、静态分配、重启计划、备份、升级检测…）

返回结构刻意对齐原 OpenAPI REST 的形状，协调器的解析层无需感知
当前用的是哪一档。仅填令牌的旧配置仍走 REST（只读）。

注意：iKuai 对 /Action/call 有突发请求防护（code 2005「Invalid
characters」），这里做了串行化 + 调用间隔 + 自动重试。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json as _json
import time as _time
from typing import Any

import aiohttp

from .const import LOGGER

REQUEST_TIMEOUT = 12
CALL_INTERVAL = 0.15  # 调用间隔，避免触发路由器突发防护
RETRY_BACKOFF = (0.8, 1.6, 3.0)  # 2005 限流重试间隔


class IkuaiLegacyError(Exception):
    """传统接口异常。"""


class IkuaiLegacyAuthError(IkuaiLegacyError):
    """账号密码错误。"""


class IkuaiLegacyClient:
    """基于 sess_key Cookie 的经典接口客户端（密码档主通道）。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        username: str,
        password: str,
        verify_ssl: bool = False,
    ) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._verify_ssl = verify_ssl
        self._sess_key: str | None = None
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        self.available = False
        self.auth_rejected = False
        # 最近一次 async_login 各次尝试的结果：ok / rejected / unreachable / no_session
        self._login_outcomes: set[str] = set()

    @property
    def base_url(self) -> str:
        return self._base

    # ------------------------------------------------------------------ 登录
    async def async_login(self) -> bool:
        """登录并保存 sess_key；V4 固件自动升级 HTTPS + 新载荷。

        V4 alpha 起 API 只在 HTTPS 提供：HTTP 端口对所有 /Action/* 返回
        Nginx 401 页面（HTML，解析不出 JSON）。另外 V4 前端登录改发
        ``passwd=md5(密码) + pass=base64("salt_11"+密码)`` 双字段，
        实测老载荷在 HTTPS 上仍被接受，故先用老载荷，被拒再换 V4 载荷。

        登录失败时 :attr:`auth_rejected` 只在路由器**有应答且明确没给
        sess_key**（JSON 里的拒绝）时为 True；连不上 / 超时 / 只回了 HTML
        页面都不算凭据问题，调用方应按"稍后重试"处理（ConfigEntryNotReady），
        否则路由器重启或断电后 HA 先起来就会被卡在"重新认证"。
        """
        self._login_outcomes.clear()
        if await self._login_once():
            self.available = True
            self.auth_rejected = False
            return True
        # HTTP 网关整站 401（V4 把 API 挪去 HTTPS）→ 升级 scheme 重试一次
        if self._base.startswith("http://"):
            LOGGER.info(
                "iKuai HTTP 接口无响应（可能是 V4 固件），自动升级为 HTTPS 重试"
            )
            self._base = "https://" + self._base.split("://", 1)[1]
            if await self._login_once():
                self.available = True
                self.auth_rejected = False
                return True
        # HTTPS 下仍被拒：改用 V4 前端登录载荷再试一次
        if await self._login_once(v4_payload=True):
            LOGGER.info("iKuai 使用 V4 登录载荷认证成功")
            self.available = True
            self.auth_rejected = False
            return True
        self.available = False
        self.auth_rejected = "rejected" in self._login_outcomes
        return False

    async def _login_once(self, v4_payload: bool = False) -> bool:
        """按指定载荷发一次登录请求，拿到 sess_key 记 True。"""
        if v4_payload:
            body = {
                "username": self._username,
                "passwd": hashlib.md5(self._password.encode()).hexdigest(),
                "pass": base64.b64encode(
                    ("salt_11" + self._password).encode()
                ).decode(),
                "mod-passwd": 1,
            }
        else:
            body = {
                "username": self._username,
                "passwd": hashlib.md5(self._password.encode()).hexdigest(),
                "passcode": "",
                "login": True,
            }
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.post(
                    f"{self._base}/Action/login",
                    json=body,
                    headers={
                        "Content-Type": "application/json;charset=UTF-8",
                        "isAjax": "1",
                    },
                    ssl=None if self._verify_ssl else False,
                ) as resp:
                    payload = await _safe_json(resp)
                    cookies = {k: m.value for k, m in resp.cookies.items()}
        except Exception as err:  # noqa: BLE001
            LOGGER.debug("iKuai 传统接口登录失败: %s", err)
            self.available = False
            self._login_outcomes.add("unreachable")
            return False

        key = cookies.get("sess_key") or payload.get("sess_key")
        if not key:
            # payload 为空多半是 HTML/401 页面（scheme 问题），否则才是凭据被拒
            LOGGER.debug(
                "iKuai 登录被拒（%s），payload=%s",
                "HTML/401" if not payload else "路由器有应答",
                payload,
            )
            self._login_outcomes.add("rejected" if payload else "no_session")
            return False

        self._sess_key = key
        self._login_outcomes.add("ok")
        return True

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Cookie": f"username={self._username}; login=1; sess_key={self._sess_key}",
            "Content-Type": "application/json;charset=UTF-8",
            "Referer": f"{self._base}/",
        }

    # ------------------------------------------------------------------ 调用
    async def async_call(
        self,
        func_name: str,
        action: str = "show",
        param: dict[str, Any] | None = None,
        *,
        _retry: bool = True,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        """调用 ``/Action/call``，串行化并自动重登/重试。

        ``raise_on_error=True`` 供写操作使用：爱快返回非成功码（如 3001
        参数不合法）时抛错，避免静默失败让上层误报成功。
        """
        async with self._lock:
            return await self._call_locked(
                func_name, action, param, _retry=_retry, raise_on_error=raise_on_error
            )

    async def _call_locked(
        self,
        func_name: str,
        action: str,
        param: dict[str, Any] | None,
        *,
        _retry: bool = True,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        if not self._sess_key and not await self.async_login():
            # 路由器明确拒绝才走重新认证；连不上是暂时性故障，交给协调器沿用缓存
            if self.auth_rejected:
                raise IkuaiLegacyAuthError("未登录")
            raise IkuaiLegacyError("尚未登录，且路由器无响应")

        payload = await self._async_call_once(func_name, action, param)
        code = payload.get("code")

        # 2005 在经典接口里既可能是突发防护限流，也可能是参数非法（例如
        # comment 含中文/空格，message 会写明 "Invalid characters: ..."）。
        # 用有限次退避重试替代原来的无限递归；若 message 明确是非法字符，
        # 立即抛出带原因的错误，让上层能直接看到，而不是栈溢出。
        if code == 2005:
            message = str(payload.get("message") or "")
            if "Invalid characters" in message:
                raise IkuaiLegacyError(f"iKuai {func_name} 参数非法: {message}")
            for _backoff in RETRY_BACKOFF:
                await asyncio.sleep(_backoff)
                payload = await self._async_call_once(func_name, action, param)
                code = payload.get("code")
                if code != 2005:
                    break
            if code == 2005:
                LOGGER.debug("iKuai %s 持续限流（2005），本轮放弃", func_name)
                return {}

        # 会话过期：重登后重试一次（_retry=False 保证只递归一次）
        if code in (1008, 10014) or payload.get("Result") == 10014:
            self._sess_key = None
            if _retry and await self.async_login():
                return await self._call_locked(
                    func_name, action, param, _retry=False, raise_on_error=raise_on_error
                )
            # 重登时路由器没应答（重启中 / 断网）不是凭据失效：抛普通错误让协调器
            # 沿用上一轮数据，别把一次网络抖动升级成 ConfigEntryAuthFailed
            if self.auth_rejected:
                raise IkuaiLegacyAuthError("会话已过期，且路由器拒绝了重新登录")
            raise IkuaiLegacyError("会话已过期，重新登录时路由器无响应")

        if code not in (0, None) and payload.get("Result") != 30000:
            msg = f"iKuai {func_name}/{action} 返回 code={code} message={payload.get('message')}"
            if raise_on_error:
                raise IkuaiLegacyError(msg)
            if action != "show":
                # 写操作（重启计划 / 备份 / 测速 / 体检…）被路由器拒绝不能只留 debug 日志：
                # 按钮侧会照常提示"已开始"，排查时全靠这一条告警
                LOGGER.warning("iKuai 写操作被路由器拒绝：%s", msg)
            else:
                LOGGER.debug(msg)
            return {}

        data = payload.get("results") or payload.get("Data") or {}
        return data if isinstance(data, dict) else {}

    async def _async_call_once(
        self, func_name: str, action: str, param: dict[str, Any] | None
    ) -> dict[str, Any]:
        """发一次 HTTP 请求并解析 JSON，自带节流与超时（不涉及重试/递归）。"""
        wait = CALL_INTERVAL - (_time.monotonic() - self._last_call)
        if wait > 0:
            await asyncio.sleep(wait)

        body = {"func_name": func_name, "action": action, "param": param or {}}
        payload: dict[str, Any] = {}
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.post(
                    f"{self._base}/Action/call",
                    json=body,
                    headers=self._headers,
                    ssl=None if self._verify_ssl else False,
                ) as resp:
                    payload = await _safe_json(resp)
        except Exception as err:  # noqa: BLE001
            raise IkuaiLegacyError(str(err)) from err
        finally:
            self._last_call = _time.monotonic()
        return payload

    # ================================================================ 监控读取
    # 以下方法的返回结构与 OpenAPI REST 完全一致，协调器无需区分档位。

    async def get_system(self) -> dict[str, Any]:
        return await self.async_call("monitor_system", "show", {"TYPE": "sysinfo"})

    async def get_clients(self) -> dict[str, Any]:
        return await self.async_call(
            "monitor_lanip",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "today_total", "ORDER": "desc", "LIMIT": 500},
        )

    async def get_interfaces(self) -> dict[str, Any]:
        stream = await self.async_call("monitor_iface", "show", {"TYPE": "iface_stream"})
        check = await self.async_call("monitor_iface", "show", {"TYPE": "iface_check"})
        return {
            "iface_stream": stream.get("iface_stream", []),
            "iface_check": check.get("iface_check", []),
        }

    async def get_wireless(self) -> dict[str, Any]:
        # x86/虚拟机固件无无线（X-Support-wifi: 0）；有无线时回真实数据
        res = await self.async_call("wifi", "show", {})
        return res or {}

    async def get_wireless_score(self) -> dict[str, Any]:
        return {}

    async def get_ipv6_traffic(self) -> dict[str, Any]:
        return await self.async_call("ipv6_stream", "show", {})

    async def get_traffic_summary(self) -> dict[str, Any]:
        """终端流量排行：以「今日流量」为准，上/下行用累计值近似。"""
        res = await self.async_call(
            "monitor_lanip",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "today_total", "ORDER": "desc", "LIMIT": 100},
        )
        rows = res.get("data", []) if isinstance(res, dict) else []
        terminal = [
            {
                "mac": row.get("mac"),
                "ip_addr": row.get("ip_addr"),
                "comment": row.get("termname") or row.get("comment"),
                "username": row.get("username"),
                "sum_total": row.get("today_total"),
                "sum_total_up": row.get("total_up"),
                "sum_total_down": row.get("total_down"),
            }
            for row in rows
            if isinstance(row, dict)
        ]
        return {
            "terminal": terminal,
            "terminal_total": res.get("total", len(terminal)),
            "terminal_total_flow": sum(int(t.get("sum_total") or 0) for t in terminal),
        }

    async def get_offline_clients(self, limit: int = 20) -> dict[str, Any]:
        res = await self.async_call(
            "audit_terminal_log",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "logout_time", "ORDER": "desc", "LIMIT": limit},
        )
        rows = res.get("data", []) if isinstance(res, dict) else []
        return {
            "offline_data": [
                {**row, "client_vendor": row.get("systype")}
                for row in rows
                if isinstance(row, dict)
            ]
        }

    async def get_protocol_stats(self, mac: str, ip: str) -> dict[str, Any]:
        # 经典接口无单终端协议统计，服务层返回空列表
        return {"data": []}

    # ------------------------------------------------------------------ 日志
    async def get_message_center(self) -> dict[str, Any]:
        return await self.async_call(
            "msgcenter",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "id", "ORDER": "desc", "LIMIT": 30},
        )

    async def get_presence_log(self) -> dict[str, Any]:
        return await self.async_call(
            "audit_terminal_log",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "id", "ORDER": "desc", "LIMIT": 20},
        )

    async def get_terminal_directory(self) -> dict[str, str]:
        """从「终端上下线历史」整理 mac → 名称 的名录。"""
        res = await self.async_call(
            "audit_terminal_log",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "id", "ORDER": "desc", "LIMIT": 2000},
        )
        directory: dict[str, str] = {}
        for item in res.get("data", []) if isinstance(res, dict) else []:
            if not isinstance(item, dict):
                continue
            mac = str(item.get("mac") or "").strip().lower().replace("-", ":")
            name = str(item.get("termname") or item.get("comment") or "").strip()
            if not mac or not name or name == "--":
                continue
            directory.setdefault(mac, name)
        return directory

    async def get_system_log(self) -> dict[str, Any]:
        """系统事件：经典接口用「告警」当来源（msgcenter 覆盖大部分场景）。"""
        return await self.async_call(
            "warning", "show", {"TYPE": "total,data", "ORDER_BY": "id", "ORDER": "desc", "LIMIT": 20}
        )

    async def get_ddns_log(self) -> dict[str, Any]:
        return {}

    async def get_wireless_log(self) -> dict[str, Any]:
        return {}

    # ================================================================ 安全控制
    async def get_mac_mode(self) -> dict[str, Any]:
        return await self.async_call("acl_mac", "show", {"TYPE": "acl_mac"})

    async def get_mac_rules(self) -> dict[str, Any]:
        return await self.async_call(
            "acl_mac",
            "show",
            {"TYPE": "total,data", "ORDER_BY": "id", "ORDER": "asc", "LIMIT": 500},
        )

    async def set_mac_mode(self, mode: int) -> None:
        await self.async_call("acl_mac", "seting", {"acl_mac": mode}, raise_on_error=True)

    async def add_mac_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self.async_call(
            "acl_mac", "add", _classic_rule_payload(payload), raise_on_error=True
        )

    async def update_mac_rule(self, rule_id: int, payload: dict[str, Any]) -> None:
        # 经典接口的 edit 要求全量规则字段，先取现有规则合并补丁
        rules = (await self.get_mac_rules()).get("data", [])
        rule = next((r for r in rules if r.get("id") == rule_id), None)
        if not isinstance(rule, dict):
            raise IkuaiLegacyError(f"MAC 规则 {rule_id} 不存在，可能已被删除")
        merged = {**rule, **payload, "id": rule_id}
        await self.async_call("acl_mac", "edit", _classic_rule_payload(merged), raise_on_error=True)

    async def delete_mac_rule(self, rule_id: int) -> None:
        await self.async_call("acl_mac", "del", {"id": str(rule_id)}, raise_on_error=True)

    async def get_arp_options(self) -> dict[str, Any]:
        return await self.async_call("arp", "show", {"TYPE": "options"})

    async def set_arp_filter(self, enabled: bool) -> None:
        await self.async_call("arp", "seting", {"arp_filter": 1 if enabled else 0})

    async def get_stream_control(self) -> dict[str, Any]:
        return await self.async_call("stream_control", "show", {"TYPE": "stream_ctl_mode"})

    async def set_stream_control(self, enabled: bool) -> None:
        await self.async_call("stream_control", "seting", {"stream_ctl_mode": 1 if enabled else 0})

    async def get_upnp_config(self) -> dict[str, Any]:
        """UPnP 服务配置（``upnpd``，enabled 为 yes/no）。"""
        return await self.async_call("upnpd", "show", {})

    async def set_upnp(self, enabled: bool) -> None:
        """切换 UPnP 服务总开关：整行读出改 enabled 后回存。"""
        res = await self.async_call("upnpd", "show", {})
        rows = (res or {}).get("data") if isinstance(res, dict) else None
        if not rows:
            raise IkuaiLegacyError("upnpd 配置为空，无法切换 UPnP 开关")
        row = dict(rows[0])
        row["enabled"] = "yes" if enabled else "no"
        await self.async_call("upnpd", "save", row)

    async def set_dnat_rule_enabled(self, rule_id: int, enabled: bool) -> None:
        """启用/停用一条端口映射（dnat）：整行读出改 enabled 后回存。

        dnat edit 要求带全字段，缺字段会丢弃原值，必须先 show 再改。
        """
        res = await self.async_call("dnat", "show", {})
        rows = (res or {}).get("data") if isinstance(res, dict) else None
        row = next(
            (r for r in (rows or []) if isinstance(r, dict) and r.get("id") == rule_id),
            None,
        )
        if row is None:
            raise IkuaiLegacyError(f"端口映射规则 {rule_id} 不存在，可能已被删除")
        row = dict(row)
        row["enabled"] = "yes" if enabled else "no"
        await self.async_call("dnat", "edit", row)

    # ================================================================ 系统维护
    async def get_backup(self) -> dict[str, Any]:
        return await self.async_call("backup", "show", {"TYPE": "backup_info"})

    async def trigger_backup(self) -> None:
        await self.async_call("backup", "create", {})

    async def get_upgrade(self) -> dict[str, Any]:
        return await self.async_call("upgrade", "show", {"TYPE": "data,fileinfo"})

    async def get_upgrade_status(self) -> dict[str, Any]:
        res = await self.async_call("upgrade", "show", {"TYPE": "auto_upgrade"})
        auto = res.get("auto_upgrade", {}) if isinstance(res, dict) else {}
        # 经典接口字段名是 auto_upgrade_status(x)，REST 是 status(x)
        return {
            "auto_upgrade": {
                "status": auto.get("status", auto.get("auto_upgrade_status")),
                "status_msg": auto.get("status_msg", auto.get("auto_upgrade_status_msg", "")),
            }
        }

    async def check_upgrade(self) -> None:
        await self.async_call("upgrade", "check_newest_ver", {})

    async def start_upgrade(self) -> None:
        # 爱快 Web「版本升级 → 立即升级」实际调用：
        # func_name=upgrade, action=update_auto, param={type:"system"}
        # 之前误以为 update_auto 只是自动升级开关才禁用，前端代码已证实 type=system 就是在线升级。
        await self.async_call("upgrade", "update_auto", {"type": "system"}, raise_on_error=True)

    async def get_disks(self) -> dict[str, Any]:
        return await self.async_call("disk_mgmt", "show", {})

    async def get_dhcp_static(self) -> dict[str, Any]:
        return await self.async_call("dhcp_static", "show", {"TYPE": "static_total,static_data"})

    async def get_reboot_schedules(self) -> dict[str, Any]:
        return await self.async_call("reboots", "show", {"TYPE": "total,data", "limit": "0,50"})

    async def add_reboot_schedule(self, payload: dict[str, Any]) -> None:
        await self.async_call("reboots", "add", payload)

    async def delete_reboot_schedule(self, schedule_id: int) -> None:
        await self.async_call("reboots", "del", {"id": str(schedule_id)})

    async def reconnect_wan(self, interface_id: int = 1) -> None:
        """重拨指定 WAN 口（PPPoE 重连）。"""
        await self.async_call("wan", "link_pppoe_reconnect", {"id": interface_id})

    # ================================================================ V4 扩展
    # 以下端点面向 iKuai OS 4.x（老固件若不支持对应 func，async_call 返回空
    # dict，协调器/实体侧安全降级为不可用）。

    async def get_lan_overview(self) -> dict[str, Any]:
        """全局实时流量 + 各网口链路状态（V4 ``lan`` 聚合端点）。

        一次调用同时拿 ``stream``（全局连接数/速率/累计流量）与
        ``ether_info``（每网口链路/速率/双工）。老固件若无 ``lan`` 端点，
        退回 ``monitor_stream``，只补 stream 部分。
        """
        res = await self.async_call(
            "lan", "show", {"TYPE": "ether_info,snapshoot,wan_vlan_fail,stream"}
        )
        if res:
            return res
        # 老固件兼容：monitor_stream 只有 stream 部分
        stream = await self.async_call("monitor_stream", "show", {"TYPE": "stream"})
        return {"stream": stream.get("stream", {})} if isinstance(stream, dict) else {}

    async def get_warnings(self) -> dict[str, Any]:
        """按级别的告警计数（V4 告警中心）。"""
        return await self.async_call("warning", "show", {"TYPE": "level_total"})

    async def get_speedtest(self) -> dict[str, Any]:
        """最近一次线路测速结果（含各 WAN 口下载/上传，Kbps）。"""
        return await self.async_call("speedtest", "show", {"TYPE": "recent_data"})

    async def async_speedtest_start(self, interfaces: str) -> None:
        """对指定 WAN 口发起一次线路测速（V4）。"""
        await self.async_call("speedtest", "start", {"interface": interfaces})

    async def get_app_flow(self) -> dict[str, Any]:
        """应用流量排行（V4 ``monitor_app_flow/protocol_flow``）。

        老固件无此端点时 ``async_call`` 返回空 dict，实体安全降级。
        """
        # V4 端点实际 TYPE 为 proto3_day（当天应用流量排行）；
        # protocol_flow 会被路由器回 2007 unknown TYPE。
        return await self.async_call("monitor_app_flow", "show", {"TYPE": "proto3_day"})

    async def get_terminal_stats(self) -> dict[str, Any]:
        """按终端的今日流量/设备类型统计（V4 ``audit_terminal_stat``）。"""
        return await self.async_call("audit_terminal_stat", "show", {})

    async def get_dhcp6_leases(self) -> dict[str, Any]:
        """IPv6 租约列表（V4 ``dhcp6_lease/client_list``）。"""
        return await self.async_call("dhcp6_lease", "show", {"TYPE": "client_list"})

    async def get_homepage(self, wans: list[str] | None = None) -> dict[str, Any]:
        """Web 首页大盘聚合接口（V4 ``homepage``）。

        TYPE 与 Web 4.0 首页卡片一一对应（均从真机前端 JS 里核实）：
        sysstat=系统信息/固件详情；terminal=终端流量排行 TOP20；
        app_flow=10 类应用流量分布；comprehensive_health=综合健康分
        （路由体检结果）；connection_current=连接状态（TCP/UDP/有线/无线终端）；
        wlan_health_overview=WLAN 健康概览（AP/无线终端）；wan_quality_history=
        WAN 链路质量历史（时延/抖动/丢包率，按分钟采样）。

        ``wan_quality_history`` 不带参数只返回默认路由 WAN 的样本，
        这里按 ``wans`` 逐口带 ``quality_interface`` 再取一轮并合并。
        单 TYPE 失败重试 2 次（与其他端点并发时偶发被路由器限流），
        最终仍失败降级为空 dict。
        """
        results: dict[str, Any] = {}
        for ttype in (
            "sysstat",
            "terminal",
            "app_flow",
            "comprehensive_health",
            "connection_current",
            "wlan_health_overview",
            "wan_quality_history",
        ):
            for attempt in range(3):
                try:
                    res = await self.async_call(
                        "homepage", "show", {"TYPE": ttype}
                    )
                    if isinstance(res, dict) and res:
                        results[ttype] = res
                        break
                    # 空响应：重试（限流时路由器常回空）
                    results[ttype] = {}
                    if attempt == 2:
                        LOGGER.warning("homepage TYPE=%s 空响应: %r", ttype, res)
                except Exception as err:  # noqa: BLE001 — 单 TYPE 失败不拖垮整轮
                    results[ttype] = {}
                    if attempt == 2:
                        LOGGER.warning("homepage TYPE=%s 调用失败: %r", ttype, err)
                if attempt < 2:
                    await asyncio.sleep(1)

        # 链路质量逐口补齐：不带参数只有默认路由 WAN 的样本
        # wans 可能是调用方传来的 set（configured_wans），切片前先转 list
        wans = list(wans) if wans else []
        if wans:
            existing = results.get("wan_quality_history")
            merged: list[Any] = []
            if isinstance(existing, dict):
                rows0 = existing.get("wan_quality_history")
                if isinstance(rows0, list):
                    merged = list(rows0)
            elif isinstance(existing, list):
                merged = list(existing)
            seen = {
                (r.get("interface"), r.get("timestamp"))
                for r in merged
                if isinstance(r, dict)
            }
            for wan in wans[:4]:
                try:
                    per = await self.async_call(
                        "homepage",
                        "show",
                        {"TYPE": "wan_quality_history", "quality_interface": wan},
                    )
                except Exception:  # noqa: BLE001 — 单口失败不拖垮整轮
                    per = {}
                rows = (
                    per.get("wan_quality_history", [])
                    if isinstance(per, dict)
                    else []
                )
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    key = (row.get("interface"), row.get("timestamp"))
                    if key not in seen:
                        merged.append(row)
                        seen.add(key)
            results["wan_quality_history"] = {"wan_quality_history": merged}
        return results

    async def get_hardware_info(self) -> dict[str, Any]:
        """硬件规格：CPU 型号/核心/主板/内存/硬盘/PCI（V4 ``hardwareinfo``）。"""
        return await self.async_call("hardwareinfo", "show", {})

    async def get_syscheck(self) -> dict[str, Any]:
        """路由体检结果（扩展服务-工具箱-路由体检，``iksyscheck``）。

        score=-1 表示从未体检或体检被清空；体检动作见 ``start_syscheck``。
        """
        return await self.async_call("iksyscheck", "show", {"TYPE": "data"})

    async def start_syscheck(self) -> None:
        """发起一次路由体检（等价于 Web「快速体检」按钮，约 30 秒出分）。"""
        await self.async_call("iksyscheck", "start", {})

    async def get_v4_extras(
        self, previous: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Web 4.0 增值端点批量读取（只读）。

        每个端点单独容错：老固件/无权限返回空 dict，实体安全降级。
        端点均来自用户真机（192.168.2.1）验证过的func_name。

        ``previous`` 传上一轮结果：某一路被限流/超时返回空时沿用旧值，
        调用方（如端口映射开关同步）就不会把一次瞬时失败当成"配置被清空"。
        """
        previous = previous if isinstance(previous, dict) else {}
        specs = {
            "dhcp_overview": ("dhcp_server", "show", {}),
            "dhcp_leases": ("dhcp_lease", "show", {}),
            "static_routes": ("static_rt", "show", {}),
            "route_table": ("static_rt_table", "show", {}),
            "dnat": ("dnat", "show", {}),
            "upnp_leases": ("upnpd_leases", "show", {}),
            "upnp_config": ("upnpd", "show", {}),
            "rule_tables": ("url_black", "show", {}),
            "syslog": ("syslog-sysevent", "show", {}),
            "dial_log": ("syslog-wanpppoe", "show", {}),
            "terminal_log": ("audit_terminal_log", "show", {}),
            "cflow": ("cflow", "show", {}),
            "watchdog": ("watchdog", "show", {}),
            "snmp": ("netsnmp", "show", {}),
            "vrrp": ("vrrp_config", "show", {}),
            "firewall_status": ("firewall", "show", {"TYPE": "status"}),
        }
        results: dict[str, Any] = {}
        for name, (func, action, param) in specs.items():
            try:
                res = await self.async_call(func, action, param)
                results[name] = res if isinstance(res, dict) and res else (previous.get(name) or {})
            except IkuaiLegacyAuthError:
                raise
            except Exception:
                results[name] = previous.get(name) or {}
        return results

    async def async_wake(self, mac: str) -> None:
        """经路由器向局域网设备发送网络唤醒魔术包（V4 ``wakeup/wake_mac``）。"""
        await self.async_call("wakeup", "wake_mac", {"mac": mac.upper()})

    async def reboot(self) -> None:
        await self.async_call("reboots", "reboots", {})


def _classic_rule_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """把 HA 侧的规则 payload 转成经典接口接受的形状。

    主要差异是 ``time``：REST 接受 ``"00:00-23:59"`` 字符串，
    经典接口要求 ``{"object": {}, "custom": [...]}`` 对象。
    """
    out = {k: v for k, v in payload.items() if k != "time"}
    time_val = payload.get("time")
    if isinstance(time_val, dict):
        out["time"] = time_val
    elif isinstance(time_val, str) and "-" in time_val:
        start, _, end = time_val.partition("-")
        out["time"] = {
            "object": {},
            "custom": [
                {
                    "start_time": start.strip(),
                    "end_time": end.strip(),
                    "type": "weekly",
                    "weekdays": "1234567",
                    "comment": "",
                }
            ],
        }
    return out


async def _safe_json(resp: aiohttp.ClientResponse) -> dict[str, Any]:
    """读取响应并容错解析（iKuai 老接口可能返回 GBK 或非法 JSON）。"""
    raw = await resp.read()
    for encoding in ("utf-8", "gbk", "gb18030", "latin-1"):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - 兜底
        text = raw.decode("utf-8", errors="ignore")

    text = text.replace('"data":timeout', '"data":[]')
    try:
        data = _json.loads(text, strict=False)
    except _json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}
