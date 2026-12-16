<div align="center">

# 爱快路由器

**面向 Home Assistant 的爱快路由器深度集成**<br>
**iKuai Router — A first-class Home Assistant integration for iKuai routers**

*本地优先 · 密码直连 · 完整读写 · 无需云服务*

[![Home Assistant Marketplace](https://img.shields.io/badge/Home%20Assistant-Marketplace-41BDF5.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2024.11%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![Version](https://img.shields.io/github/v/release/MarcPolaris/iKuai-Router)](https://github.com/MarcPolaris/iKuai-Router/releases)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[![Open in Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)



**简体中文** | [English](README.en.md)
</div>

---

面向 **iKuai 爱快路由器** 的 Home Assistant 自定义集成。默认直连路由器管理密码，
走经典 `/Action/call` 接口，获得与 Web 管理页一致的完整读写能力；也可只填 OpenAPI
令牌，以只读方式接入（兼容旧配置）。

设计上参考了 [PraxiGEN/ha_ikuai_connect](https://github.com/PraxiGEN/ha_ikuai_connect)
（令牌方案）和 [dscao/ikuai](https://github.com/dscao/ikuai)（传统 `/Action/call`
方案），后者的登录与控制流程构成本集成的默认主通道。

### 目录

| <div align="center">章节</div> | <div align="center">内容</div> |
| :-- | :-- |
| [架构](#架构) | 从路由器接口到 HA 实体的数据流 |
| [亮点](#亮点) | 这个集成能做什么 |
| [支持范围](#支持范围) | HA 与固件版本要求，实测环境 |
| [安装](#安装) | Marketplace 一键安装或手动安装 |
| [认证方式](#认证方式) | 管理密码（推荐）或 OpenAPI 令牌 |
| [配置](#配置) | 连接参数与全部选项 |
| [实体](#实体) | 按设备分组的完整实体清单 |
| [服务](#服务) | 8 个服务与开箱即用的示例 |
| [排错](#排错) | 常见现象与处理办法 |
| [已知限制](#已知限制) | 哪些功能有意不做及原因 |
| [调试日志](#调试日志) | 打开 debug 日志 |

### 架构

```mermaid
flowchart LR
    R["爱快路由器<br/>经典 /Action/call"] -->|"管理账号 + 密码"| G["legacy.py"]
    L["爱快路由器<br/>OpenAPI v4 · 只读可选"] -.->|"Bearer 令牌"| A["api.py"]
    G --> C["DataUpdateCoordinator"]
    A -.-> C
    C --> S["传感器 · 二元传感器"]
    C --> W["开关 · 选择器 · 按钮"]
    C --> T["设备追踪"]
    C --> E["事件 · 文本 · 服务"]
    S --> HA["Home Assistant"]
    W --> HA
    T --> HA
    E --> HA
    style R fill:#e8f4fd,stroke:#41BDF5
    style L fill:#e8f4fd,stroke:#41BDF5
    style C fill:#e8f4fd,stroke:#41BDF5
    style HA fill:#e8f4fd,stroke:#41BDF5
```

> 所有通信仅发生在局域网内；集成访问的是路由器本地的登录接口或 OpenAPI，不经过云端。管理密码与令牌都由 Home Assistant 加密存储。

### 亮点

| | |
| :--: | :--: |
| **🔑 管理密码直连** | 推荐直接填路由器管理员账号密码，走经典接口获得与 Web 管理页一致的完整读写；HTTPS 优先，自动跟随 302 重探测协议和端口，自签证书无需额外配置。 |
| **📊 一卡看全貌** | 概况聚合传感器把固件、CPU / 内存、连接数、WAN IP、在线终端、DHCP 绑定、今日流量与最新备份收进一张卡。 |
| **📶 每条 WAN 都盯着** | 逐接口速率 / 流量 / 连接数，每条 WAN 独立线路状态，掉线立刻可见；备用 WAN 实体默认禁用，实体列表不吵。 |
| **🛡 终端管理不用开发者工具** | MAC 输入框 + 拉黑 / 解封按钮，粘贴即点。 |
| **🪶 只填令牌也能用** | 只有 OpenAPI 令牌时以只读模式接入，兼容旧配置；需要 MAC 控制、流控、重拨等操作时随时补上账号密码升级为完整读写。 |

### 支持范围

- Home Assistant **2024.11** 及以上（实测 **2026.11.0**）
- iKuai 固件 **4.0 及以上**（OpenAPI v4 在 3.x 及更早版本上不存在）
- 推荐使用路由器管理员账号密码；只读接入可改用 OpenAPI 令牌

已实测环境：`4.0.315-alpha x64`，双 WAN PPPoE，49 台有线终端，无无线网卡；并在 `4.0.318-alpha` 上复测通过。

### 安装

**Marketplace（推荐）**

[![在 Marketplace 中打开](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)

Home Assistant 2026.11 起，HACS 已被内置的 **Marketplace（应用市场）** 取代。本仓库不在默认目录中，需要按链接添加：

1. **设置 → Marketplace → 右上角「从链接添加」**。
2. 粘贴 `https://github.com/MarcPolaris/iKuai-Router`。内容类型会自动识别为**集成**；如果弹窗要求选择，请手动选「集成」。
3. 打开仓库页面，点 **安装**。
4. 若 Home Assistant 提示需要重启，从「修复」里重启，再到**设置 → 设备与服务** 添加集成。

从 HACS 升级过来的用户无需任何操作——升级到 2026.11 或更新版本时，已安装内容和自定义仓库会自动迁移。

<details>
<summary>Home Assistant 2026.10 及更早（HACS）</summary>

1. HACS → 右上角 ⋮ → **自定义存储库** → 添加 `https://github.com/MarcPolaris/iKuai-Router`，类别选**集成**。
2. 搜索 **iKuai Router** 并安装。
3. 重启 Home Assistant。

</details>

**手动安装**

把 `custom_components/ikuai_router` 整个目录复制到 HA 配置目录的 `custom_components/` 下，重启。手动安装不会收到更新通知。

#### 更新

Marketplace 会为本仓库创建一个 update 实体，新版本出现在**设置 → 更新**中并附带发布说明；更新集成后需重启 Home Assistant 生效。

#### 卸载

在 Marketplace 打开本仓库页面，右上角三点菜单 → **卸载**。若集成仍在配置中，先在 **设置 → 设备与服务**中删除该条目，或直接选「删除并卸载」。

### 认证方式

**推荐：管理员账号密码**——填路由器 Web 管理页同款账号密码，走经典接口，拥有完整读写能力（MAC 访问控制、智能流控、WAN 重拨、固件升级、重启等）。

**可选：OpenAPI 令牌**——只读接入，适合只想看数据、不想把管理密码交给 Home Assistant 的场景。创建方法：

路由器后台 → **系统设置 → 账户设置 / 爱快云** → 新建 API 令牌。
令牌是一串 Base64 样式的字符，只显示一次，创建后立刻复制保存。

> 集成会先试 `https://`，失败再回退 `http://`，并跟随 302 的 `Location`
> 重新探测真实协议和端口。**地址只填 `192.168.2.1`**，不要带 `http://`。

### 配置

**设置 → 设备与服务 → 添加集成 → iKuai Router**

| <div align="center">字段</div> | <div align="center">说明</div> |
| :-- | :-- |
| 路由器地址 | 例如 `192.168.2.1`（不带协议） |
| 管理员账号 / 密码 | 推荐，与路由器 Web 管理页相同 |
| OpenAPI 令牌 | 可选，只读接入 |
| 校验 SSL 证书 | 自签证书请保持**关闭** |

添加后点「配置」进入选项：

| <div align="center">选项</div> | <div align="center">默认</div> | <div align="center">说明</div> |
| :-- | :-- | :-- |
| 追踪的终端 | 空 | 多选在线终端，只有被选中的才生成 `device_tracker` |
| 手动添加终端 | 空 | 逗号分隔的**设备名或 MAC**，用于补录当前不在线的设备 |
| 为追踪终端生成速率/在线实体 | 关 | 每个终端 +3 个实体 |
| 离线宽限 | 2 分钟 | 短暂掉线不立刻变 `not_home`，避免自动化抖动 |
| 轮询间隔 | 15 秒 | 主间隔：三档未单独设置时的兜底值 |
| 系统/接口/存储刷新间隔 | 60 秒 | 系统状态、网口、存储、固件检查等慢变数据 |
| 终端/流量刷新间隔 | 15 秒 | 终端在线、速率、流量等实时数据 |
| 日志/事件刷新间隔 | 30 秒 | 日志与事件拉取 |
| CPU / 内存 / 磁盘告警阈值 | 85 / 90 / 90 % | 超过即对应二元传感器置位 |
| 启用传统接口 | 关 | 初始只填了令牌时，可在此补上账号密码升级为完整读写 |

轮询为**三档分时**：各档按各自间隔采集，未到间隔复用上一轮缓存。心跳取三档最快值；
建议系统档不要设得过低（默认 60 秒足够），否则慢变数据会白白加重路由器负担。
配置条目名跟随路由器的**设备名称**（Web 系统概览/基本设置页，路由器侧改名自动跟随），
主设备名固定为「系统概览」不变。

所有实体按设备分组，分组名对齐 iKuai OS 4.0 Web 一级菜单（系统概览／监控中心／网络配置／策略中心／系统管理／扩展服务／日志告警／终端监控）。密码档 V4 增值端点在老固件/令牌档下自动降级为不可用，不影响其它功能。

### 实体

实体按设备分组，子设备通过 `via_device` 挂在主设备下。下列数量来自参考环境
（2 个 WAN、1 个 LAN、1 块硬盘、无无线）。

#### 系统概览（主设备/路由器，对齐 Web 首页大盘）

**综合健康分**（0-100，数据来自路由体检（扩展服务-工具箱-路由体检），与 Web 显示完全一致；属性带最后体检时间、异常项数、体检明细、固件构建日期/架构/企业版等首页 sysstat 信息。没体检过时显示 unknown，按「路由体检」按钮即可出分）。
运行时长、在线终端数、连接数、上传/下载速度、WAN IP、今日总流量（属性带**终端流量排行 TOP20**，对齐 Web 首页那张卡；声明 DATA_SIZE，可在更多信息里切换 k/M/G 单位）。
首页「在线连接状态」卡：TCP 连接数、UDP 连接数、有线终端、无线终端。
首页「WLAN 健康概览」卡：AP 总数（属性带在线/离线 AP、无线终端 2.4G/5G 分布与健康分布、高干扰/高负载 AP）。
每个 WAN 口的「链路质量」：实时时延（属性带抖动、丢包率），WAN 口数量自动跟随路由器配置（只有 wan1 就只有 wan1）。
每个 lan/wan 接口的实时速率、累计上传/下载、连接数、IPv4 地址、在线时长、线路状态，以及对应的「重拨 WAN」按钮（vnet 等虚拟口仍留在网络配置）。

#### 监控中心

负载与流量：CPU 使用率、内存使用率、累计上传/下载。
全局流量：全局连接数、上传/下载速率、累计上传/下载。
行为洞察：流量最高应用（属性带 **10 类应用流量分布**，对齐 Web 首页「应用/协议流量排行」）、今日分流连接数。
二元传感器：CPU 高负载、内存高占用。
事件：终端上下线。

#### 网络配置

DHCP 服务（已启用服务端数，属性带租约/静态绑定明细）、IPv6 租约数、静态绑定数量、静态路由数、路由表条目数。
每物理网口一个链路二元传感器（eth0/eth1/…，速率/双工/MAC 在属性里）。vnet 等虚拟口的实时速率/连接数/IPv4 也在这一组。
在线 AP 数（有无线 AP 的机器才出现）。

#### 策略中心

全局 MAC 访问控制模式（黑/白名单选择器）以及每条 MAC 规则一个开关，在路由器上增删规则后开关自动增删。
「非绑定 MAC 禁止上网」「智能流控」对应 Web「策略中心 → ARP防护 → ARP绑定」里的设置项。
终端类型数（属性带各类型终端数与今日流量）、规则统计、UPnP 映射数、端口映射数。
**端口映射开关与明细**：每条端口映射一个开关（启用/停用即时生效），「端口映射数」属性带全部规则明细（WAN 口/协议/外部端口/内部地址）；路由器上增删映射后开关自动增删。
防火墙状态（只读，对应 Web 防火墙总开关）。
「拉黑输入的 MAC」「删除输入的 MAC」按钮，配合 MAC 输入框使用。

#### 系统管理

固件版本、固件更新状态、固件有更新、最新备份、硬件信息（CPU 型号，属性带核心/主板/内存/硬盘/PCI）、双机热备状态、磁盘（有硬盘时）、CPU 温度、日志分区空间不足二元传感器。
按钮：检测固件更新、开始固件升级（会真的刷固件并重启主路由，全屋断网几分钟，请自行选择时间点）、备份配置、重启路由器。

#### 扩展服务（密码档 + iKuai OS 4.x 才出现）

最近测速下载（属性带各 WAN 口上下行）+ 发起线路测速按钮（自动挑有 IP 且正常的 WAN 口，跳过异常口）。
SNMP 服务状态、健康检测状态。

#### 日志告警

告警数量、日志统计（系统日志条数，属性带拨号/终端日志条数与最近一条明细）、消息中心事件（对齐 Web「日志告警」：用户日志/功能日志/系统日志/消息通知/告警信息）。

#### 终端监控（有追踪终端时才出现）

每个被追踪的终端生成一个 `device_tracker`，来源为路由器，状态是
`home` / `not_home`，属性含 IP、MAC、厂商；无线终端还有 SSID 和信号强度。
每个追踪终端另有下载/上传速率传感器，并带「在线状态」二元传感器。
可在「实体设置 → 高级」里给它挂一个区域。

### 服务

| <div align="center">服务</div> | <div align="center">用途</div> |
| :-- | :-- |
| `ikuai_router.get_traffic_ranking` | 当日终端流量排行（`limit`，默认 100） |
| `ikuai_router.get_protocol_stats` | 单终端协议分布 |
| `ikuai_router.get_offline_history` | 最近下线的终端 |
| `ikuai_router.add_mac_rule` / `delete_mac_rule` | 增删 MAC 访问控制规则 |
| `ikuai_router.block_client` | 封禁终端，`minutes` 到点自动解封 |
| `ikuai_router.unblock_client` | 解除本集成添加的封禁 |
| `ikuai_router.call_api` | 直接调用任意 OpenAPI 路径（探索未封装接口） |

`block_client` 只在**黑名单模式**下可用。白名单模式下"封禁"会变成放行，
所以服务会直接报错阻止。

#### 示例

孩子设备定时断网两小时：

```yaml
action: ikuai_router.block_client
data:
  mac: "2a:56:85:f2:58:93"
  minutes: 120
```

线路掉线 2 分钟报警：

```yaml
triggers:
  - trigger: state
    entity_id: binary_sensor.wan1_connectivity
    to: "off"
    for: "00:02:00"
actions:
  - action: notify.persistent_notification
    data:
      title: WAN1 掉线
      message: WAN1 已连续 2 分钟不可用。
```

用追踪的手机做回家判断：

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

> 实体 ID 取决于你的设备名称，请到 **开发者工具 → 状态** 里核对真实值。

### 排错

| <div align="center">现象</div> | <div align="center">原因</div> | <div align="center">处理</div> |
| :-- | :-- | :-- |
| 提示"当前令牌没有这项权限" | 部分接口按 API 账号授权；参考环境里 `/system/upgrade:check` 返回 `403 / code 1002` | 去路由器给该账号放开权限；「检测固件更新」会静默退化为重读已知固件状态 |
| 实体 ID 是 `sensor.ikuai_4_0_315_cpu_usage` 这种拼音 | HA 用本地化后的实体名生成 `entity_id`，中文界面得到拼音 ID | 在界面上重命名实体即可 |
| 追踪的手机在 home / not_home 之间反复跳 | iPhone 对每个 Wi-Fi 轮换私有 MAC 地址 | 给该 SSID 关掉「私有无线局域网地址」，或把新 MAC 加进追踪列表 |
| 固件升级后失效 | OpenAPI 路径和传统接口会话流程在大版本间可能变化 | 反馈时附固件版本与失败路径的 `ikuai_router.call_api` 输出 |
| 没有无线实体 | 无线实体只在检测到 AP 时创建 | 软路由无射频不会生成，属正常情况 |
| 点升级 / 备份按钮后没立刻完成 | 两者是长任务，按钮只负责触发 | 看「固件更新状态」传感器确认结果 |

<details>
<summary><b>协议与端点说明（供参考）</b></summary>

- 主路径：`/Action/call`，管理账号密码登录、`sess_key` 会话认证，提供与 Web 管理页一致的完整读写。
- 可选只读路径：`/api/v4.0/...`，Bearer 令牌认证；集成先试 HTTPS，跟随 302 重新探测真实协议与端口。
- 固件版本与设备名取自 `monitoring/system` 的 `sysinfo.verinfo`，升级后自动刷新，不会停留在首次配置时的版本号。

</details>

### 已知限制

- **重启**通过「一次性重启计划」实现，实际约 1 分钟后重启；重启、固件升级等控制按钮都需要密码模式，仅令牌接入时不可用。
- 固件升级和备份是长耗时操作，按钮只负责触发，结果看「固件更新状态」传感器。
- 传统接口（ARP / 流控 / WAN 重拨）依赖前端登录会话，固件大版本升级后更容易失效。
- 无线相关实体只在检测到 AP 时创建，软路由无网卡不会生成。
- 端口转发、DMZ、UPnP 在实测固件的 OpenAPI v4 里没有暴露（返回 404），因此有意不做。

### 调试日志

```yaml
logger:
  logs:
    custom_components.ikuai_router: debug
```

---

### 致谢与许可

- [PraxiGEN/ha_ikuai_connect](https://github.com/PraxiGEN/ha_ikuai_connect) — OpenAPI v4 字段映射与端点梳理
- [dscao/ikuai](https://github.com/dscao/ikuai) — 传统接口登录流程与开关定义
- [MIT](LICENSE)。本项目是上述两个项目的衍生作品，署名见 `LICENSE`。
