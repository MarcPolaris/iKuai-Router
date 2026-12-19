"""iKuai Router 集成服务。"""
from __future__ import annotations

import re
import time
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .api import IkuaiError
from .const import DOMAIN, LOGGER, MODE_BLACKLIST
from .coordinator import IkuaiCoordinator, normalize_mac
from .legacy import IkuaiLegacyError

# 爱快经典接口 acl_mac/add 的 comment 字段不接受中文或空格（会返回 2005
# "Invalid characters"）。留空即可，封禁规则靠 tagname 前缀识别。
BLOCK_COMMENT = ""
BLOCK_TAG_PREFIX = "HA_Block_"
# add_mac_rule 服务的默认备注：同样不能含中文和空格，用下划线连接的 ASCII 标记
RULE_COMMENT = "Added_by_HomeAssistant"


def block_tagname(mac: str) -> str:
    """生成封禁规则的 tagname：爱快不接受冒号，用 MAC 去掉分隔符的后 6 位。"""
    suffix = normalize_mac(mac).replace(":", "")[-6:].upper()
    return f"{BLOCK_TAG_PREFIX}{suffix}"

SERVICES: tuple[str, ...] = (
    "get_traffic_ranking",
    "get_protocol_stats",
    "get_offline_history",
    "add_mac_rule",
    "delete_mac_rule",
    "block_client",
    "unblock_client",
    "call_api",
    "wake_on_lan",
)


async def _write(func: Any, *args: Any) -> Any:
    """写操作统一报错：路由器拒绝（无权限 / 参数非法）或网络失败转成
    HomeAssistantError，自动化里能看到失败原因，而不是一段 traceback。"""
    try:
        return await func(*args)
    except (IkuaiError, IkuaiLegacyError) as err:
        raise HomeAssistantError(f"iKuai 操作失败：{err}") from err


def _coordinator(hass: HomeAssistant, device_id: str | None = None) -> IkuaiCoordinator:
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN)
        if getattr(entry, "runtime_data", None) is not None
    ]
    if not entries:
        raise ServiceValidationError("没有已加载的 iKuai Router 实例")

    if device_id:
        device = dr.async_get(hass).async_get(device_id)
        if device:
            for entry in entries:
                if entry.entry_id in device.config_entries:
                    return entry.runtime_data
        raise ServiceValidationError(f"找不到设备 {device_id} 对应的路由器")

    if len(entries) == 1:
        return entries[0].runtime_data
    raise ServiceValidationError("存在多个 iKuai 实例，请通过 device_id 指定目标路由器")


async def async_setup_services(hass: HomeAssistant) -> None:
    """注册服务（全局只注册一次）。"""
    if hass.services.has_service(DOMAIN, "call_api"):
        return

    async def get_traffic_ranking(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        res = await coordinator.api.get_traffic_summary()
        devices = [
            {
                "name": item.get("comment") or item.get("username") or item.get("mac"),
                "mac": normalize_mac(item.get("mac")),
                "ip": item.get("ip_addr"),
                "total_mb": round(int(item.get("sum_total") or 0) / 1024 / 1024, 2),
                "up_mb": round(int(item.get("sum_total_up") or 0) / 1024 / 1024, 2),
                "down_mb": round(int(item.get("sum_total_down") or 0) / 1024 / 1024, 2),
            }
            for item in res.get("terminal", [])
            if isinstance(item, dict)
        ]
        devices.sort(key=lambda x: x["total_mb"], reverse=True)
        limit = int(call.data.get("limit") or 100)
        return {
            "total_mb": round(int(res.get("terminal_total_flow") or 0) / 1024 / 1024, 2),
            "client_count": res.get("terminal_total"),
            "devices": devices[:limit],
        }

    async def get_protocol_stats(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        mac = normalize_mac(call.data["mac"])
        ip = call.data.get("ip") or (coordinator.client_by_mac(mac) or {}).get("ip")
        if not ip:
            raise ServiceValidationError("无法确定该终端的 IP，请手动传入 ip")
        res = await coordinator.api.get_protocol_stats(mac, ip)
        protocols = [
            {
                "name": item.get("proto_name"),
                "total_mb": round(int(item.get("total") or 0) / 1024 / 1024, 2),
            }
            for item in res.get("data", [])
            if isinstance(item, dict) and int(item.get("total") or 0) > 0
        ]
        protocols.sort(key=lambda x: x["total_mb"], reverse=True)
        return {"mac": mac, "ip": ip, "protocols": protocols}

    async def get_offline_history(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        limit = max(int(call.data.get("limit") or 20), 1)
        # 经典接口的终端日志里，在线终端的记录排在最前（它们的 logout_time 每分钟刷新成
        # 当前时间），所以要多取一些再滤掉在线终端，否则默认 20 条全是正在上网的设备
        res = await coordinator.api.get_offline_clients(limit * 5 + 60)
        online = (coordinator.data or {}).get("clients_online", {})
        online = online if isinstance(online, dict) else {}
        # 同一台终端的多次历史会话只留最近的一条（logout_time 最大）
        latest: dict[str, tuple[float, dict[str, Any]]] = {}
        for item in res.get("offline_data", []):
            if not isinstance(item, dict):
                continue
            mac = normalize_mac(item.get("mac"))
            if not mac or mac in online:
                continue
            try:
                logout_at = float(item.get("logout_time") or 0)
            except (TypeError, ValueError):
                logout_at = 0.0
            if mac not in latest or logout_at >= latest[mac][0]:
                latest[mac] = (logout_at, item)
        history = []
        for mac, (_, item) in sorted(latest.items(), key=lambda kv: kv[1][0], reverse=True)[:limit]:
            history.append(
                {
                    "name": item.get("termname") or item.get("client_model") or mac,
                    "mac": mac,
                    "ip": item.get("ip_addr"),
                    "logout_time": item.get("logout_time"),
                    "total_mb": round(
                        (int(item.get("total_up") or 0) + int(item.get("total_down") or 0))
                        / 1024
                        / 1024,
                        2,
                    ),
                    "vendor": item.get("client_vendor"),
                }
            )
        return {"history": history}

    async def add_mac_rule(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        mac = normalize_mac(call.data["mac"])
        payload = {
            "mac": mac,
            "enabled": "yes",
            "tagname": call.data.get("tagname") or f"HA_{mac[-5:]}",
            # 默认备注不能带中文/空格（路由器会拒绝），显式传了 comment 则尊重用户
            "comment": call.data.get("comment") or RULE_COMMENT,
            "expires": call.data.get("expires", 0),
            "strategy": "day",
            "cycle_time": "all",
            "time": "00:00-23:59",
        }
        await _write(coordinator.api.add_mac_rule, payload)
        await coordinator.async_request_refresh()

    async def delete_mac_rule(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        await _write(coordinator.api.delete_mac_rule, int(call.data["rule_id"]))
        await coordinator.async_request_refresh()

    async def block_client(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        security = (coordinator.data or {}).get("security", {})
        if security.get("mode") != MODE_BLACKLIST:
            raise ServiceValidationError(
                "当前路由器为白名单模式，临时封禁会在白名单下变成放行。"
                "请先在「策略中心 - 全局访问控制模式」切换到黑名单。"
            )

        mac = normalize_mac(call.data["mac"])
        minutes = int(call.data.get("minutes", 0))
        expires = int(time.time()) + minutes * 60 if minutes > 0 else 0
        client = coordinator.client_by_mac(mac)
        await _write(
            coordinator.api.add_mac_rule,
            {
                "mac": mac,
                "enabled": "yes",
                "tagname": block_tagname(mac),
                "comment": BLOCK_COMMENT,
                "expires": expires,
                "strategy": "day",
                "cycle_time": "all",
                "time": "00:00-23:59",
            },
        )
        LOGGER.info("已临时封禁 %s（%s 分钟）", client.get("name", mac), minutes or "永久")
        await coordinator.async_request_refresh()

    async def unblock_client(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        mac = normalize_mac(call.data["mac"])
        rules = (coordinator.data or {}).get("security", {}).get("rules", {})
        removed = 0
        for rule_id, rule in rules.items():
            if normalize_mac(rule.get("mac")) != mac:
                continue
            if not str(rule.get("tagname") or "").startswith(BLOCK_TAG_PREFIX):
                continue
            await _write(coordinator.api.delete_mac_rule, int(rule_id))
            removed += 1
        if not removed:
            raise ServiceValidationError(f"{mac} 没有由本集成添加的封禁规则")
        await coordinator.async_request_refresh()

    async def call_api(call: ServiceCall) -> ServiceResponse:
        coordinator = _coordinator(hass, call.data.get("device_id"))
        api = coordinator.api
        path = str(call.data["path"])
        if hasattr(api, "_sess_key"):
            # 密码档（经典接口）：path 当 func_name，method 当 action（默认 show）
            if not re.fullmatch(r"[A-Za-z0-9_\-]+", path):
                raise ServiceValidationError("经典接口模式下 path 必须是 func_name（字母、数字、下划线、连字符）")
            action = (call.data.get("method") or "show").lower()
            if action in ("get", "read"):
                action = "show"
            params = call.data.get("params")
            if isinstance(params, str):
                import json

                params = json.loads(params) if params.strip() else {}
            return await api.async_call(path, action, params or {})
        # 令牌档：path 直接拼在 base_url 后面，必须限定为路由器本机的 /api/ 路径，
        # 否则形如 "@other.host/" 的 path 会把 Bearer 令牌发往别的域名
        if not path.startswith("/api/") or "@" in path or "://" in path:
            raise ServiceValidationError("path 必须是以 /api/ 开头的路由器本机接口路径")
        return await api.async_call(
            call.data.get("method", "GET"),
            path,
            params=call.data.get("params"),
            timeout=float(call.data.get("timeout", 15)),
            raw=bool(call.data.get("return_raw", False)),
        )

    async def wake_on_lan(call: ServiceCall) -> ServiceResponse:
        """经路由器向局域网设备发送网络唤醒魔术包（密码档 V4 能力）。"""
        coordinator = _coordinator(hass, call.data.get("device_id"))
        legacy = coordinator.legacy
        if legacy is None or not legacy.available:
            raise ServiceValidationError(
                "网络唤醒需要密码档（用户名/密码）且路由器在线，令牌档不支持"
            )
        mac = normalize_mac(call.data["mac"])
        await _write(legacy.async_wake, mac)
        return {"mac": mac, "sent": True}

    device_field = {vol.Optional("device_id"): cv.string}

    hass.services.async_register(
        DOMAIN,
        "get_traffic_ranking",
        get_traffic_ranking,
        schema=vol.Schema(
            {**device_field, vol.Optional("limit", default=100): vol.All(int, vol.Range(min=1, max=500))}
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "get_protocol_stats",
        get_protocol_stats,
        schema=vol.Schema(
            {**device_field, vol.Required("mac"): cv.string, vol.Optional("ip"): cv.string}
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "get_offline_history",
        get_offline_history,
        schema=vol.Schema(
            {**device_field, vol.Optional("limit", default=20): vol.All(int, vol.Range(min=1, max=200))}
        ),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN,
        "add_mac_rule",
        add_mac_rule,
        schema=vol.Schema(
            {
                **device_field,
                vol.Required("mac"): cv.string,
                vol.Optional("tagname"): cv.string,
                vol.Optional("comment"): cv.string,
                vol.Optional("expires", default=0): vol.All(int, vol.Range(min=0)),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "delete_mac_rule",
        delete_mac_rule,
        schema=vol.Schema({**device_field, vol.Required("rule_id"): cv.positive_int}),
    )
    hass.services.async_register(
        DOMAIN,
        "block_client",
        block_client,
        schema=vol.Schema(
            {
                **device_field,
                vol.Required("mac"): cv.string,
                vol.Optional("minutes", default=0): vol.All(int, vol.Range(min=0, max=10080)),
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "unblock_client",
        unblock_client,
        schema=vol.Schema({**device_field, vol.Required("mac"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        "call_api",
        call_api,
        schema=vol.Schema(
            {
                **device_field,
                vol.Required("path"): cv.string,
                vol.Optional("method", default="GET"): vol.In(
                    ["GET", "POST", "PUT", "PATCH", "DELETE"]
                ),
                vol.Optional("params"): vol.Any(None, cv.string, dict, list),
                vol.Optional("timeout", default=15): vol.All(vol.Coerce(float), vol.Range(min=1, max=120)),
                vol.Optional("return_raw", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        "wake_on_lan",
        wake_on_lan,
        schema=vol.Schema(
            {
                **device_field,
                vol.Required("mac"): cv.string,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )


async def async_unload_services(hass: HomeAssistant) -> None:
    for service in SERVICES:
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
