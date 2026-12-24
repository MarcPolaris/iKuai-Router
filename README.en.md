<div align="center">

<a id="ikuai-router"></a>
# iKuai Router

**A deep Home Assistant integration for iKuai routers**  
LAN direct · Admin-password auth · Full read/write · No cloud required

[![Release](https://img.shields.io/github/v/release/MarcPolaris/iKuai-Router?style=for-the-badge&logo=github&color=41BDF5)](https://github.com/MarcPolaris/iKuai-Router/releases)
[![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)](LICENSE)
[![Marketplace](https://img.shields.io/badge/Home%20Assistant-Marketplace-41BDF5?style=for-the-badge)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.8%2B-41BDF5.svg?style=for-the-badge)](https://www.home-assistant.io/)
[![Stars](https://img.shields.io/github/stars/MarcPolaris/iKuai-Router?style=for-the-badge&color=FFD700)](https://github.com/MarcPolaris/iKuai-Router/stargazers)

[![LAN-direct architecture](https://img.shields.io/badge/Architecture-LAN%20direct-success?style=flat-square)](#how-it-works)
[![Password auth / token read-only](https://img.shields.io/badge/Auth-password%20%2F%20token-41BDF5?style=flat-square)](#configuration)
[![Tiered polling](https://img.shields.io/badge/Polling-tiered-7B68EE?style=flat-square)](#configuration)
[![EN / 中文](https://img.shields.io/badge/Language-English%20%2F%20%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-D29922?style=flat-square)](README.md)
[![iKuai OS 4.0+](https://img.shields.io/badge/Firmware-iKuai%20OS%204.0%2B-D73A4A?style=flat-square)](#supported-firmware)

[Quick start](#quick-start) · [Highlights](#highlights) · [How it works](#how-it-works) · [Supported firmware](#supported-firmware) · [Installation](#installation) · [Configuration](#configuration) · [Entities](#entities) · [Automation examples](#automation-examples) · [Troubleshooting](#troubleshooting) · [Docs and updates](#docs-and-updates) · [Feedback](#feedback)

**English** | [简体中文](README.md)

</div>

> **Scope**: targets **iKuai routers** through the router's own local management API, with all traffic staying on your LAN. The recommended path is the router admin username/password for the same full read/write control as the web UI; an OpenAPI token can be used instead for read-only access. Verified firmware is listed below; other versions need your own testing.

---

<a id="quick-start"></a>
## 🚀 Quick start

Three steps: **add repository → install integration → add device**

1. **Add repository**: Settings → Marketplace → **Add from link** (top right) → paste `https://github.com/MarcPolaris/iKuai-Router`, content type **Integration**.
2. **Install**: open the repository page and select **Install**; if prompted to restart, restart from **Repairs**.
3. **Add integration**: Settings → Devices & services → Add integration → search **iKuai Router** → enter the router address, then the admin username/password (recommended) or an OpenAPI token.

[![Open in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)

<a id="highlights"></a>
## ✨ Highlights

| Capability | Details |
| :-- | :-- |
| 🔑 **Admin-password auth** | Recommended: sign in with the router admin account over the legacy API for the same full read/write control as the web UI; HTTPS first with automatic 302 re-detection of the real scheme and port. Self-signed certificates need no extra setup. |
| 📊 **One-card overview** | Health score, uptime, online clients, connections, WAN IP, today's traffic and the latest backup — key status on one screen. |
| 📶 **Every WAN, watched** | Per-interface rate / traffic / connections, IPv4 and uptime; a dedicated connectivity sensor and link quality for each WAN, so a drop is visible immediately. |
| 🛡 **Client management, no developer tools** | MAC input plus Block / Delete buttons — paste and press. Traffic ranking, protocol breakdown and offline history are ready-made services. |
| 🪶 **Token-only mode works too** | With just an OpenAPI token the integration runs read-only, compatible with older configs; add the admin account any time to unlock MAC control, stream control, WAN reconnect and more. |
| ⏱ **Tiered polling** | System / client / log tiers fetch on their own intervals and reuse cached data between runs; every interval is configurable. |
| 🔄 **IP change needs no re-adding** | After the address changes or the admin password is updated, use *Reconfigure* in the entry's three-dot menu — entity IDs, history and automations are preserved. |
| 🌍 **Multilingual** | English, 简体中文. |

**Entity platforms**: sensor · binary_sensor · switch · select · button · device_tracker · event · text · update

<a id="how-it-works"></a>
<a id="architecture"></a>
## 🔌 How it works

| Setup | Connection | Runtime |
| :-- | :-- | :-- |
| 1. Enter the router address (IP only, no `http://`)<br>2. Admin username/password recommended (full read/write), or just an OpenAPI token (read-only) | 1. Try HTTPS first, fall back to HTTP, follow 302 redirects to re-detect the real scheme and port<br>2. Password mode uses legacy `/Action/call` + `sess_key` session; token mode uses OpenAPI v4 (Bearer)<br>3. Credentials are kept in Home Assistant's local config storage (`.storage`, not encrypted) | 1. Three polling tiers: system 60 s / client 15 s / log 30 s, cached data reused before the next run<br>2. Writes take effect immediately; state is re-read on each tier's schedule<br>3. All traffic stays on the LAN, no cloud relay |

```mermaid
flowchart LR
    R["iKuai router<br/>Legacy /Action/call"] -->|"admin user + password"| G["legacy.py"]
    L["iKuai router<br/>OpenAPI v4 · read-only optional"] -.->|"Bearer token"| A["api.py"]
    G --> C["DataUpdateCoordinator"]
    A -.-> C
    C --> S["Sensors · Binary sensors"]
    C --> W["Switches · Selects · Buttons"]
    C --> T["Device trackers"]
    C --> E["Events · Text · Services"]
    S --> HA["Home Assistant"]
    W --> HA
    T --> HA
    E --> HA
    style R fill:#e8f4fd,stroke:#41BDF5
    style L fill:#e8f4fd,stroke:#41BDF5
    style C fill:#e8f4fd,stroke:#41BDF5
    style HA fill:#e8f4fd,stroke:#41BDF5
```

> The integration talks to the router's own login API or OpenAPI — the same data your browser and the iKuai app use. No cloud, no firmware changes.

**Details and caveats**

| Topic | Behaviour |
| :-- | :-- |
| **Automatic scheme and port detection** | Enter only an IP such as `192.168.2.1`, without `http://`. The integration tries `https://` first, falls back to `http://`, and follows the `Location` of 302 redirects to re-detect the real scheme and port. |
| **Insufficient token permissions** | Some endpoints are gated per API account; `/system/upgrade:check` returns `403 / code 1002` on the reference router. "Check for updates" silently falls back to re-reading the known firmware state. Grant the account more permissions on the router if needed. |
| **Breaks after a firmware upgrade** | OpenAPI paths and the legacy session flow can change between major versions. When reporting, include your firmware version and the `ikuai_router.call_api` output of the failing path. |
| **Entry title and device name** | The config entry title follows the router's **device name** shown on the web System overview / basic settings page and updates automatically when renamed on the router. The main device name stays fixed as "System overview"; a name you changed manually is never overwritten. |
| **Groups follow the web menu** | Entities are grouped by iKuai OS 4.0 web top-level menus (System overview / Monitoring / Network configuration / Policy Center / System management / Extension services / Log & alerts / Client monitor). Entity IDs and unique IDs are unaffected. |
| **V4 endpoint degradation** | Password-auth-only V4 endpoints degrade to unavailable on older firmware or token-only setups, without affecting anything else. |
| **Reboot and long tasks** | Reboot is implemented through a one-shot reboot schedule and takes effect about a minute later. Firmware upgrade and backup are long-running: the buttons only trigger them, watch the firmware status sensor for the result. |
| **Privacy** | All traffic stays on your LAN. Credentials are kept in Home Assistant's local config storage (`.storage/core.config_entries`, plain JSON) and are never sent elsewhere; protect your HA config directory the way you protect the router password. |

<a id="supported-firmware"></a>
## 📊 Supported firmware

**✅ Verified** (firmware `4.0.315-alpha x64` and `4.0.318-alpha`, both re-verified)

| Item | Requirement / verified |
| :-- | :-- |
| Home Assistant | **2026.8** or newer (sub-devices rely on `DeviceInfo.via_device_id`; on earlier versions sub-device entities cannot be registered; tested on **2026.12.2**) |
| iKuai firmware | **4.0+** — OpenAPI v4 does not exist on 3.x and earlier |
| Authentication | Admin username/password (recommended, full read/write); OpenAPI token (read-only) |
| Tested setup | Dual-WAN PPPoE, 49 wired clients, no wireless radio |

> On older firmware (V3) new capabilities degrade safely: entities whose endpoints are missing show as unavailable without affecting existing features. **Tested another version? Please [open an issue](https://github.com/MarcPolaris/iKuai-Router/issues) with the version so the table can grow.**

<a id="installation"></a>
## 📦 Installation

**Requirements**: Home Assistant ≥ 2026.8

**Marketplace (recommended, 2026.11 and newer)**

Home Assistant 2026.11 replaced HACS with the built-in **Marketplace**. This repository is not in the default catalog, so add it by link:

1. **Settings → Marketplace → Add from link** (top right).
2. Paste `https://github.com/MarcPolaris/iKuai-Router`, content type **Integration**.
3. Open the repository page and select **Install**.
4. If a restart is required, restart from **Repairs**, then add the integration under **Settings → Devices & services**.

Already on HACS? Nothing to do — HACS content and custom repositories migrate automatically when upgrading to 2026.11 or newer.

<details>
<summary>Home Assistant 2026.10 and older (HACS)</summary>

1. HACS → top-right ⋮ → **Custom repositories** → add `https://github.com/MarcPolaris/iKuai-Router`, category **Integration**.
2. Search for **iKuai Router** and install it.
3. Restart Home Assistant.

</details>

**Manual**: copy the whole `custom_components/ikuai_router` folder into your HA `config/custom_components/` directory and restart. A manual install gets no update notifications.

<a id="configuration"></a>
## ⚙️ Configuration

**Add integration**: Settings → Devices & services → Add integration → iKuai Router

| Option | Default | Description |
| :-- | :-- | :-- |
| Host | — | e.g. `192.168.2.1`, IP only, no scheme |
| Admin username / password | — | Recommended; same as the router web UI, full read/write |
| OpenAPI token | empty | Optional; read-only access. Fill at least one of password and token |
| Verify SSL certificate | off | Leave **off** for self-signed certificates |

**Getting a token**: router web UI → **System Settings → Account Settings / iKuai Cloud** → create an API token. The token is a Base64-looking string; copy it immediately, it is only shown once.

**Entry three-dot menu → Reconfigure**: if the address changes or the admin password is updated, there is no need to delete and re-add the integration. Update the address / username / password / token there and submit — the connection is revalidated and HTTPS/HTTP is detected again, while all entity IDs and history are preserved.

After setup, open **Configure** under **Settings → Devices & services → iKuai Router** to tune:

| Option | Default | Description |
| :-- | :-- | :-- |
| Tracked clients | none | Multi-select of online clients; only these get a `device_tracker` |
| Add trackers manually | empty | Comma-separated names or MACs for devices that are currently offline |
| Create rate/online entities for tracked clients | off | +3 entities per tracked client |
| Offline grace | 2 min | Keeps `home` briefly so automations don't flap |
| Scan interval | 15 s | Master interval: fallback when a per-tier interval is not set |
| System/interface/storage interval | 60 s | Slow-changing data: system status, ports, storage, firmware checks |
| Client/traffic interval | 15 s | Real-time data: client presence, rates, traffic |
| Log/event interval | 30 s | Log and event fetching |
| CPU / memory / disk thresholds | 85 / 90 / 90 % | Drives the corresponding binary sensors |

> Polling is **tiered**: each tier fetches on its own interval and reuses the previous round's cached data before then; the coordinator heartbeat is the fastest tier. Keep the system tier at its 60 s default — setting it too low needlessly loads the router.
>
> Changing the **login method** (token / admin credentials) is done via the integration card's "Reconfigure" entry (with connection validation); the options page no longer handles credentials.

<a id="entities"></a>
## 🔍 Entities

Entities are grouped by device, with sub-devices linked via `via_device_id`. The table below follows the iKuai OS 4.0 web top-level menus; details are from the reference setup (2 WAN, 1 LAN, 1 disk, no wireless).

| Group | Entities and details |
| :-- | :-- |
| **System overview** (hub device) | **Health score** (0-100, from the router health check, identical to what the web UI shows; attributes carry last check time, abnormal count, check detail and firmware build date / architecture / enterprise info, unknown until a check is run). Uptime, online clients, connection count, upload/download speed, WAN IP, today's traffic (attributes carry the **TOP20 terminal traffic ranking**; declared as DATA_SIZE so k/M/G units can be switched). Web "connection status" card: TCP / UDP connections, wired / wireless terminals. Web "WLAN health" card: total APs (attributes carry online/offline APs, 2.4G/5G distribution, health distribution, high-interference / high-load APs). Per-WAN "link quality": live latency (attributes carry jitter and packet loss); WAN sensors follow the router configuration. Per lan/wan interface: live rate, cumulative upload/download, connections, IPv4 address, uptime and connectivity (virtual ports such as vnet stay under Network configuration). |
| **Monitoring center** | CPU usage, memory usage, cumulative upload/download. Global connections, global upload/download rate and totals. Top app by traffic (attributes carry the **10-category app traffic distribution**), today's connections. Binary sensors: high CPU load, high memory usage. Event: client presence. |
| **Network configuration** | DHCP service (enabled server count; leases and static bindings in attributes), IPv6 leases, DHCP static binding count, static routes, route table entries. One link binary sensor per physical port (speed/duplex/MAC in attributes); live rate / connections / IPv4 of virtual ports such as vnet also live here. Online AP count (only on devices with wireless APs). |
| **Policy Center** | Global MAC access-control mode (blacklist/whitelist select) and one switch per MAC rule, added/removed automatically when you edit rules on the router. "Block unbound MACs" and "smart stream control" map to the web "Policy Center → ARP protection → ARP binding" page. Terminal type count, rule stats, UPnP mappings and port mappings. **Port mapping switches & details**: one switch per mapping (takes effect immediately), the port-mapping count sensor lists all rules in attributes, and switches follow router changes automatically. Firewall status (read-only). "Block MACs from input" / "Delete MACs from input" buttons paired with the MAC input entity. |
| **System management** | Firmware version, **firmware update** (native update entity: lights up when an update is available, with release notes, one-click install and progress; installing waits for flashing to finish and then reminds you to reboot to apply), firmware update status, latest backup, hardware info (CPU model; cores/mainboard/memory/disk/PCI in attributes), VRRP status, disks (when present), CPU temperature, low log storage binary sensor. The existing "Check for updates / Start firmware upgrade" buttons and the firmware status sensor remain unchanged. |
| **Extension services** (password auth + iKuai OS 4.x) | Recent speedtest download (per-WAN results in attributes) plus a "Start speedtest" button (auto-picks a healthy WAN port with an IP, skipping abnormal ones). SNMP service status and watchdog status. |
| **Logs & alerts** | Warning count, log stats (system log count; dial/terminal log counts and latest entries in attributes), message center events (mirrors the web "Logs & alerts" page: user/feature/system logs, message notifications and alarm info). |
| **Client monitor** (only when clients are tracked) | Each tracked client becomes a `device_tracker` using the router as source, state `home` / `not_home`. Attributes mirror the iKuai web client details: IP, MAC, vendor, client type, device model, hostname, connection type (Wi-Fi / Ethernet), band, SSID, signal strength, uplink device, live up/down rates, totals, connection count, comment and auth username. Use **entity settings → advanced** to attach a zone. Enabling the tracked-client entity option additionally creates rate sensors and an online binary sensor. |

**Buttons**: reboot router · reconnect WAN · check for updates · start firmware upgrade · back up configuration · block MACs from input · delete MACs from input · start speedtest · router health check

<a id="automation-examples"></a>
## 🤖 Automation examples

**Services**

| Service | Purpose |
| :-- | :-- |
| `ikuai_router.get_traffic_ranking` | Today's per-client traffic ranking (`limit`, default 100) |
| `ikuai_router.get_protocol_stats` | Protocol breakdown for one client |
| `ikuai_router.get_offline_history` | Recently disconnected clients |
| `ikuai_router.add_mac_rule` / `delete_mac_rule` | Manage MAC access-control rules |
| `ikuai_router.block_client` | Block a client, auto-unblock after `minutes` |
| `ikuai_router.unblock_client` | Remove a rule created by this integration |
| `ikuai_router.call_api` | Call any OpenAPI path directly (exploration / future endpoints) |
| `ikuai_router.wake_on_lan` | Send a Wake-on-LAN magic packet through the router (password mode) |

`block_client` only works in **blacklist** mode. In whitelist mode "blocking" would actually whitelist the client, so the service refuses to run.

Block a child's tablet for two hours:

```yaml
action: ikuai_router.block_client
data:
  mac: "2a:56:85:f2:58:93"
  minutes: 120
```

Notify when a WAN line drops:

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.wan1_connectivity
    to: "off"
    for: "00:02:00"
actions:
  - action: notify.persistent_notification
    data:
      title: WAN1 down
      message: WAN1 has been offline for 2 minutes.
```

Mark presence with a tracked phone:

```yaml
triggers:
  - trigger: state
    entity_id: device_tracker.my_phone
    to: "home"
actions:
  - action: light.turn_on
    target:
      entity_id: light.hallway
```

> Entity IDs depend on your device names — check **Developer Tools → States** for the exact values.

<a id="troubleshooting"></a>
## 🩺 Troubleshooting

Logs use the `custom_components.ikuai_router` prefix. To enable debug logging:

```yaml
logger:
  logs:
    custom_components.ikuai_router: debug
```

| Symptom | Cause | Fix |
| :-- | :-- | :-- |
| "The current token lacks this permission" | Some endpoints are gated per API account; `/system/upgrade:check` returns `403 / code 1002` on the reference router | Grant the account more permissions; "Check for updates" silently falls back to re-reading the known firmware state |
| Entity IDs like `sensor.ikuai_4_0_315_cpu_usage` / pinyin | HA builds IDs from the *localized* entity name; a Chinese UI yields pinyin | Rename the entity in the UI |
| A tracked phone flaps between home / not_home | iPhones rotate their private Wi-Fi MAC address | Turn off *Private Wi-Fi Address* for that SSID, or add the new MAC |
| Nothing works after a firmware upgrade | OpenAPI paths and the legacy session flow can change between major versions | Open an issue with your firmware version and the `ikuai_router.call_api` output of the failing path |
| No wireless entities | Created only when an AP is detected | A soft router with no radio produces none — expected |
| Upgrade / backup buttons don't finish immediately | Both are long-running tasks; the button only triggers them | Watch the firmware status sensor for the result |

<details>
<summary>Protocol notes (for developers)</summary>

1. Primary path: `/Action/call` — admin username/password login with a `sess_key` session, providing the same full read/write control as the web UI.
2. Optional read-only path: `/api/v4.0/...` with Bearer token; HTTPS is tried first, following 302 redirects to re-detect the real scheme and port.
3. Firmware version and device name come from `monitoring/system` → `sysinfo.verinfo` and refresh automatically, so they never stay on the version from first setup.

</details>

<a id="docs-and-updates"></a>
## 📚 Docs and updates

- [CHANGELOG](CHANGELOG.md)
- Marketplace / HACS creates an update entity for this repository: new versions appear under **Settings → Update** with release notes. Restart Home Assistant after updating.
- To uninstall: open the repository page in Marketplace, three-dot menu (top right) → **Uninstall**. If the integration is still configured, delete the entry under **Settings → Devices & services** first, or choose "Delete and uninstall".

<a id="feedback"></a>
## 💬 Feedback

- 🐛 **Bugs / firmware compatibility**: [open an issue](https://github.com/MarcPolaris/iKuai-Router/issues)
- ⭐ **Like it**: give it a Star so more people find it

<a id="credits-and-disclaimer"></a>
## 🙏 Credits & disclaimer

- [PraxiGEN/ha_ikuai_connect](https://github.com/PraxiGEN/ha_ikuai_connect) — OpenAPI v4 field mappings and endpoint coverage
- [dscao/ikuai](https://github.com/dscao/ikuai) — legacy login flow and switch definitions
- This project is a derivative work of the two projects above, with attribution in [`LICENSE`](LICENSE); released under [MIT](LICENSE).
- Unofficial and not affiliated with or endorsed by iKuai Networks; trademarks belong to their respective owners. No official support is provided.
- Firmware upgrades may change the APIs. Control actions such as reboot and firmware upgrade interrupt the network — keep a router configuration backup and pick a suitable time; use at your own risk.

---

<p align="center"><sub>If this project helps you, please give it a ⭐ Star</sub></p>

<p align="center"><a href="#ikuai-router">⬆ Back to top</a></p>
