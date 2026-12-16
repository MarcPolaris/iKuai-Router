<div align="center">

# iKuai Router

**A first-class Home Assistant integration for iKuai routers**<br>
**爱快路由器 · Home Assistant 深度集成**

*Local-first · Admin-password auth · Full read/write · No cloud required*

[![Home Assistant Marketplace](https://img.shields.io/badge/Home%20Assistant-Marketplace-41BDF5.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.11%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![Version](https://img.shields.io/github/v/release/MarcPolaris/iKuai-Router)](https://github.com/MarcPolaris/iKuai-Router/releases)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[![Open in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)



**English** | [简体中文](README.md)
</div>

---

A Home Assistant custom integration for **iKuai (爱快) routers**. By default it
signs in with the router admin password over the legacy `/Action/call` API,
giving the same full read/write control as the router web UI; alternatively an
OpenAPI token can be used for read-only access (compatible with older configs).

### Contents

| <div align="center">Section</div> | <div align="center">What's inside</div> |
| :-- | :-- |
| [Architecture](#architecture) | Data flow from the router API to HA entities |
| [Highlights](#highlights) | What this integration does well |
| [Requirements](#requirements) | HA / firmware versions and tested environment |
| [Installation](#installation) | One-click Marketplace setup or manual install |
| [Authentication](#authentication) | Admin password (recommended) or OpenAPI token |
| [Configuration](#configuration) | Connection fields and every option |
| [Entities](#entities) | Full entity inventory, grouped by device |
| [Services](#services) | Eight services with ready-to-use examples |
| [Troubleshooting](#troubleshooting) | Common symptoms and fixes |
| [Known limitations](#known-limitations) | What is intentionally left out, and why |
| [Debug logging](#debug-logging) | Turning on debug logs |

### Architecture

```mermaid
flowchart LR
    R["iKuai router<br/>Legacy /Action/call"] -->|"admin user + password"| G["legacy.py"]
    L["iKuai router<br/>OpenAPI v4 · read-only<br/>optional"] -.->|"Bearer token"| A["api.py"]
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

> All traffic stays on the local network. The integration talks to the router's own
> login API or OpenAPI — no cloud relay. The admin password and token are stored
> encrypted by Home Assistant.

### Highlights

| | |
| :--: | :--: |
| **🔑 Admin-password auth** | Recommended: sign in with the router admin account over the legacy API for the same full read/write control as the web UI; HTTPS first with automatic 302 re-detection of the real scheme and port. Self-signed certificates need no extra setup. |
| **📊 One-card overview** | A single aggregate sensor carries firmware, CPU / memory, connections, WAN IPs, online clients, DHCP bindings, today's traffic and the latest backup. |
| **📶 Every WAN, watched** | Per-interface rate / traffic / connections, plus a dedicated connectivity sensor and uptime for each WAN. Backup WAN entities are disabled by default to keep the list clean. |
| **🛡 Client management, no developer tools** | MAC input plus Block / Delete buttons — paste and press. |
| **🪶 Token-only mode works too** | With just an OpenAPI token the integration runs read-only, compatible with older configs; add the admin account any time to unlock MAC control, stream control, WAN reconnect and more. |

### Requirements

- Home Assistant **2024.11** or newer (tested on **2026.11.0**)
- iKuai firmware **4.0+** — OpenAPI v4 does not exist on 3.x and earlier
- The router admin username and password (recommended); an OpenAPI token works for read-only access

Verified against: `4.0.315-alpha x64`, dual-WAN PPPoE, 49 wired clients, no
wireless radio; re-verified on `4.0.318-alpha`.

### Installation

**Marketplace (recommended)**

[![Open in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)

Home Assistant 2026.11 replaced HACS with the built-in **Marketplace**. This repository is not in the default catalog, so add it by link:

1. **Settings → Marketplace → Add from link** (top right).
2. Paste `https://github.com/MarcPolaris/iKuai-Router`. The content type is detected as **Integration**; pick it manually if the dialog asks.
3. Open the repository and select **Install**.
4. If Home Assistant asks for a restart, restart from the repair, then add the integration under **Settings → Devices & services**.

Already on HACS? Nothing to do - HACS content and custom repositories are migrated automatically when Home Assistant upgrades to 2026.11 or newer.

<details>
<summary>Home Assistant 2026.10 and older (HACS)</summary>

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/MarcPolaris/iKuai-Router`, category **Integration**.
2. Search for **iKuai Router** and install it.
3. Restart Home Assistant.

</details>

**Manual**

Copy the `custom_components/ikuai_router` folder into your Home Assistant `config/custom_components/` directory and restart. A manual install gets no update notifications.

#### Updating

The Marketplace creates an update entity for this repository. New versions show up under **Settings → Updates** together with their release notes; after updating an integration, restart Home Assistant to apply it.

#### Removing

Open the repository page in the Marketplace, select the three-dot menu → **Uninstall**. If the integration is still configured, remove its entry under **Settings → Devices & services** first, or use **Delete and uninstall**.

### Authentication

**Recommended: admin username and password** — the same credentials as the
router web UI, over the legacy API, with full read/write access (MAC access
control, stream control, WAN reconnect, firmware upgrade, reboot, ...).

**Optional: OpenAPI token** — read-only access, for setups that only want to
observe data without handing the admin password to Home Assistant. To create
one:

Router web UI → **System Settings → Account Settings / iKuai Cloud** → create an
API token. The token is a Base64-looking string; copy it immediately, it is only
shown once.

> The integration tries `https://` first and falls back to `http://`, following
> 302 redirects to re-detect the real scheme and port. **Just enter `192.168.2.1`**
> — do not prefix it with `http://`.

### Configuration

**Settings → Devices & Services → Add Integration → iKuai Router**

| <div align="center">Field</div> | <div align="center">Description</div> |
| :-- | :-- |
| Host | Router address, e.g. `192.168.2.1` (no scheme) |
| Admin username / password | Recommended; same as the router web UI |
| API token | Optional; read-only access |
| Verify SSL certificate | Leave **off** for self-signed certificates |

Then open **Configure** to adjust options:

| <div align="center">Option</div> | <div align="center">Default</div> | <div align="center">Description</div> |
| :-- | :-- | :-- |
| Tracked clients | none | Multi-select of online clients; only these get a `device_tracker` |
| Add trackers manually | empty | Comma-separated **names or MACs** for devices that are currently offline |
| Create rate/online entities for tracked clients | off | +3 entities per tracked client |
| Offline grace | 2 min | Keeps `home` briefly so automations don't flap |
| Scan interval | 15 s | Master interval: fallback when a per-tier interval is not set |
| System/interface/storage interval | 60 s | Slow-changing data: system status, ports, storage, firmware checks |
| Client/traffic interval | 15 s | Real-time data: client presence, rates, traffic |
| Log/event interval | 30 s | Log and event fetching |
| CPU / memory / disk thresholds | 85 / 90 / 90 % | Drives the corresponding binary sensors |
| Enable legacy API | off | Upgrade a token-only setup to full read/write by adding the admin username and password |

Polling is **tiered**: each tier fetches on its own interval and reuses cached
data between runs; the coordinator heartbeat is the fastest tier. Keep the
system tier conservative (default 60 s) to avoid needless load on the router.
The config entry title follows the router's **device name** shown on the web
System overview / basic settings page; the main device name stays fixed.

**Router moved to a new IP, or the admin password changed?** No need to delete
and re-add the integration. Open the ⋮ menu on the integration card and choose
**Reconfigure**; update the address / username / password / token and submit.
Existing entity IDs and history are preserved (HTTPS/HTTP is detected again).

All entities are grouped by device; group names align with the iKuai OS 4.0 web
UI top-level menus (System overview / Monitoring / Network configuration /
Policy Center / System management / Extension services / Log & alerts /
Client monitor). Password-auth V4 endpoints degrade to unavailable on
older firmware or token-only setups without affecting anything else.

### Entities

Entities are grouped under one hub device plus a few sub-devices, linked with
`via_device`. Counts below are from the reference setup (2 WAN, 1 LAN, 1 disk,
no wireless).

#### System overview (hub device — router, mirrors the web dashboard)

**Health score** (0-100, sourced from the router health check under
Extension services → Toolkit → Router health check, identical to what the web
UI shows; attributes carry the last check time, abnormal count, per-item check
detail and full firmware info from the web `sysstat` card. Shows unknown until
a check has been run — press the "Router health check" button to score it).
Uptime, online clients, connection count, upload/download speed, WAN IP,
today's traffic (attributes carry the **TOP20 terminal traffic ranking**,
matching the web dashboard card; declared as DATA_SIZE so k/M/G units can be
switched in the more-info dialog).
Web "connection status" card: TCP connections, UDP connections, wired
terminals, wireless terminals.
Web "WLAN health" card: total APs (attributes carry online/offline APs,
2.4G/5G client distribution and client health, high-interference / high-load
APs).
Per-WAN "link quality": live latency in ms (attributes carry jitter and packet
loss); the number of WAN sensors follows the router configuration (only wan1
configured → only one wan1 sensor).
Per lan/wan interface live rate, totals, connection count, IPv4 address,
online duration and connectivity, plus the per-WAN "reconnect" buttons (virtual
ports such as vnet stay under Network configuration).

#### Monitoring center

Load & traffic: CPU usage, memory usage, total upload/download.
Global: connections, upload/download rate, cumulative upload/download.
Behavior insight: top app by traffic (attributes carry the **10-category app
traffic distribution**, matching the web "app/protocol ranking" card),
today's connections.
Binary sensors: high CPU load, high memory usage. Events: client presence.

#### Network configuration

DHCP service (enabled server count; leases and static bindings in attributes),
IPv6 leases, DHCP static binding count, static routes, route table entries.
One link binary sensor per physical port (eth0/eth1/…, speed/duplex/MAC in
attributes). Live rate/connections/IPv4 of virtual ports such as vnet also live
in this group.
Online AP count (only on devices with wireless APs).

#### Policy Center

Global MAC access-control mode (blacklist/whitelist select) and one switch per
MAC rule, added/removed automatically when you edit rules on the router.
"Block unbound MACs" and "smart stream control" map to the web "Policy Center →
ARP protection → ARP binding" page.
Terminal type count, rule stats, UPnP mappings and port mappings.
**Port mapping switches & details**: one switch per port-mapping rule
(enable/disable takes effect immediately); the port-mapping count sensor lists
all rules in attributes (WAN interface/protocol/external port/internal
address), and switches follow rule changes on the router automatically.
Firewall status (read-only, mirrors the web firewall master switch).
"Block MACs from input" / "Delete MACs from input" buttons paired with the MAC
input entity.

#### System management

Firmware version, firmware update status, firmware update available, latest
backup, hardware info (CPU model; cores/mainboard/memory/disk/PCI in attributes),
VRRP status, disks (when present), CPU temperature, low log storage binary sensor.
Buttons: check for firmware updates, start firmware upgrade (really flashes the
firmware and reboots the router, interrupting the network for a few minutes),
back up configuration, reboot router.

#### Extension services (password auth + iKuai OS 4.x only)

Recent speedtest download (per-WAN results in attributes) plus a "Start
speedtest" button (auto-picks a healthy WAN port with an IP). SNMP service
status and watchdog status.

#### Logs & alerts

Warning count, log stats (system log count; dial/terminal log counts and latest
entries in attributes), message center events (mirrors the web "Logs & alerts"
page: user/feature/system logs, message notifications and alarm info).

#### Client monitor (only when clients are tracked)

Each tracked client becomes a `device_tracker` using the router as source. State
is `home` / `not_home`, attributes include IP, MAC, vendor and, for wireless
clients, SSID and signal. Each client also gets download/upload rate sensors and
an online binary sensor. Use **entity settings → advanced** to attach a zone.

### Services

| <div align="center">Service</div> | <div align="center">Purpose</div> |
| :-- | :-- |
| `ikuai_router.get_traffic_ranking` | Today's per-client traffic ranking (`limit`, default 100) |
| `ikuai_router.get_protocol_stats` | Protocol breakdown for one client |
| `ikuai_router.get_offline_history` | Recently disconnected clients |
| `ikuai_router.add_mac_rule` / `delete_mac_rule` | Manage MAC access-control rules |
| `ikuai_router.block_client` | Block a client, auto-unblock after `minutes` |
| `ikuai_router.unblock_client` | Remove a rule created by this integration |
| `ikuai_router.call_api` | Call any OpenAPI path directly (exploration / future endpoints) |

`block_client` only works in **blacklist** mode. In whitelist mode "blocking"
would actually whitelist the client, so the service refuses to run.

#### Examples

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

> Entity IDs depend on your device names — check the real values in
> **Developer Tools → States**.

### Troubleshooting

| <div align="center">Symptom</div> | <div align="center">Cause</div> | <div align="center">Fix</div> |
| :-- | :-- | :-- |
| "The current token lacks this permission" | Some endpoints are gated per API account; `/system/upgrade:check` returns `403 / code 1002` on the reference router | Grant the account more permissions; "Check for updates" silently falls back to re-reading the known firmware state |
| Entity IDs like `sensor.ikuai_4_0_315_cpu_usage` / pinyin | HA builds IDs from the *localized* entity name; a Chinese UI yields pinyin | Rename the entity in the UI |
| A tracked phone flaps between home / not_home | iPhones rotate their private Wi-Fi MAC address | Turn off *Private Wi-Fi Address* for that SSID, or add the new MAC |
| Nothing works after a firmware upgrade | OpenAPI paths and the legacy session flow can change between major versions | Open an issue with your firmware version and the `ikuai_router.call_api` output of the failing path |
| No wireless entities | Created only when an AP is detected | A soft router with no radio produces none — expected |
| Upgrade / backup buttons don't finish immediately | Both are long-running tasks; the button only triggers them | Watch the firmware status sensor for the result |

<details>
<summary><b>Protocol and endpoint notes</b></summary>

- Primary path: `/Action/call` — admin username/password login with a `sess_key`
  session, providing the same full read/write control as the web UI.
- Optional read-only path: `/api/v4.0/...` with Bearer token; HTTPS is tried first,
  following 302 redirects to re-detect the real scheme and port.
- Firmware version and device name come from `monitoring/system` → `sysinfo.verinfo`
  and refresh automatically, so they never stay on the version from first setup.

</details>

### Known limitations

- **Reboot** is implemented through a one-shot reboot schedule; the router reboots
  about a minute later. Control buttons like reboot and firmware upgrade require
  password mode and are unavailable in token-only mode.
- Firmware upgrade and backup are long-running: the buttons only trigger them,
  watch the firmware status sensor for the result.
- The legacy API (ARP / stream control / WAN reconnect) uses the web UI session,
  which is more likely to break on firmware updates.
- Wireless entities only appear when an AP is detected — a soft router without a
  radio produces none.
- Port forwarding, DMZ and UPnP are **not** exposed by OpenAPI v4 on the firmware
  we tested (404), so they are intentionally absent.

### Debug logging

```yaml
logger:
  logs:
    custom_components.ikuai_router: debug
```

---

### Credits and license

- [PraxiGEN/ha_ikuai_connect](https://github.com/PraxiGEN/ha_ikuai_connect) —
  OpenAPI v4 field mappings and endpoint coverage
- [dscao/ikuai](https://github.com/dscao/ikuai) — legacy login flow and switch
  definitions
- [MIT](LICENSE). This project is a derivative work of the two projects above; see
  `LICENSE` for the attribution notice.
