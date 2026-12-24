<div align="center">

<a id="爱快路由器"></a>
# 爱快路由器

**Home Assistant 的爱快路由器深度集成**  
局域网直连 · 密码直连 · 完整读写 · 无需云服务

[![Release](https://img.shields.io/github/v/release/MarcPolaris/iKuai-Router?style=for-the-badge&logo=github&color=41BDF5)](https://github.com/MarcPolaris/iKuai-Router/releases)
[![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)](LICENSE)
[![Marketplace](https://img.shields.io/badge/Home%20Assistant-Marketplace-41BDF5?style=for-the-badge)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.8%2B-41BDF5.svg?style=for-the-badge)](https://www.home-assistant.io/)
[![Stars](https://img.shields.io/github/stars/MarcPolaris/iKuai-Router?style=for-the-badge&color=FFD700)](https://github.com/MarcPolaris/iKuai-Router/stargazers)

[![架构-局域网直连](https://img.shields.io/badge/架构-局域网直连-success?style=flat-square)](#工作原理)
[![认证-密码直连 · 令牌只读](https://img.shields.io/badge/认证-密码直连%20·%20令牌只读-41BDF5?style=flat-square)](#集成选项)
[![轮询-三档分时](https://img.shields.io/badge/轮询-三档分时-7B68EE?style=flat-square)](#集成选项)
[![语言-简体中文 / English](https://img.shields.io/badge/语言-简体中文%20%2F%20English-D29922?style=flat-square)](README.en.md)
[![固件-iKuai OS 4.0+](https://img.shields.io/badge/固件-iKuai%20OS%204.0%2B-D73A4A?style=flat-square)](#支持范围)

[快速开始](#快速开始) · [功能特点](#功能特点) · [工作原理](#工作原理) · [支持范围](#支持范围) · [安装](#安装) · [集成选项](#集成选项) · [实体清单](#实体清单) · [自动化示例](#自动化示例) · [日志与排查](#日志与排查) · [文档与更新](#文档与更新) · [反馈与交流](#反馈与交流)

**简体中文** | [English](README.en.md)

</div>

> **适用范围**：面向 **iKuai 爱快路由器**，走路由器本地管理接口，全程只在家庭局域网内通信。推荐用管理员账号密码获得与 Web 管理页一致的完整读写；也可只填 OpenAPI 令牌以只读方式接入。已实测固件见下方，其他版本需自行测试。

---

<a id="快速开始"></a>
## 🚀 快速开始

三步接入：**添加仓库 → 安装集成 → 添加设备**

1. **添加仓库**：设置 → Marketplace → 右上角「从链接添加」→ 粘贴 `https://github.com/MarcPolaris/iKuai-Router`，内容类型选「集成」。
2. **安装**：打开仓库页面点 **安装**；若提示重启，从「修复」里重启 Home Assistant。
3. **添加集成**：设置 → 设备与服务 → 添加集成 → 搜索 **iKuai Router** → 填路由器地址，再填管理账号密码（推荐）或 OpenAPI 令牌。

[![在 Marketplace 中打开此仓库](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=MarcPolaris&repository=iKuai-Router&category=integration)

<a id="功能特点"></a>
## ✨ 功能特点

| 能力 | 说明 |
| :-- | :-- |
| 🔑 **管理密码直连** | 推荐直接填路由器管理员账号密码，走经典接口获得与 Web 管理页一致的完整读写；HTTPS 优先，自动跟随 302 重探测协议和端口，自签证书无需额外配置。 |
| 📊 **一卡看全貌** | 综合健康分、运行时长、在线终端、连接数、WAN IP、今日流量与最新备份，关键状态一屏可见。 |
| 📶 **每条 WAN 都盯着** | 逐接口速率 / 流量 / 连接数、IPv4 与在线时长；每条 WAN 独立线路状态和链路质量，掉线立刻可见。 |
| 🛡 **终端管理不用开发者工具** | MAC 输入框 + 拉黑 / 删除按钮，粘贴即点；终端流量排行、协议分布、离线记录都有现成服务。 |
| 🪶 **只填令牌也能用** | 只有 OpenAPI 令牌时以只读模式接入，兼容旧配置；需要 MAC 控制、流控、重拨等操作时随时补上账号密码升级为完整读写。 |
| ⏱ **三档分时轮询** | 系统 / 终端 / 日志各自间隔采集，未到间隔复用缓存；三档间隔都能在选项里调。 |
| 🔄 **IP 变了不用重加** | 换地址或改了管理密码，条目三点菜单里点 *重新配置* 改一下即可，实体 ID、历史记录和自动化都保留。 |
| 🌍 **多语言** | 简体中文、English。 |

**实体平台**：sensor · binary_sensor · switch · select · button · device_tracker · event · text · update

<a id="工作原理"></a>
<a id="架构"></a>
## 🔌 工作原理

| 配置 | 连接 | 运行 |
| :-- | :-- | :-- |
| 1. 填路由器地址（只填 IP，不带 `http://`）<br>2. 推荐填管理账号密码（完整读写），也可只填 OpenAPI 令牌（只读） | 1. 先试 HTTPS，失败回退 HTTP，跟随 302 重探测真实协议和端口<br>2. 密码档走经典 `/Action/call` + `sess_key` 会话；令牌档走 OpenAPI v4（Bearer）<br>3. 凭据由 Home Assistant 保存在本机配置存储（`.storage`，未加密） | 1. 三档分时轮询：系统 60 秒 / 终端 15 秒 / 日志 30 秒，未到期复用缓存<br>2. 写入类操作即时生效，状态按档位回读<br>3. 所有通信只走局域网，不经过云端 |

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

> 集成访问的是路由器本地的登录接口或 OpenAPI，和浏览器、爱快 App 用的是同一批数据，不需要上云、不改固件。

**注意事项细节**

| 主题 | 说明 |
| :-- | :-- |
| **协议与端口自动探测** | 地址只填 `192.168.2.1` 这样的 IP，不带 `http://`；集成先试 `https://`，失败回退 `http://`，并跟随 302 的 `Location` 重新探测真实协议和端口。 |
| **令牌权限不足** | 部分接口按 API 账号授权，参考环境里 `/system/upgrade:check` 返回 `403 / code 1002`；「检测固件更新」会静默退化为重读已知固件状态。可去路由器给账号放开权限。 |
| **固件升级后失效** | OpenAPI 路径和传统接口会话流程在大版本间可能变化，反馈时请附固件版本与失败接口的 `ikuai_router.call_api` 输出。 |
| **条目名与设备名** | 配置条目名跟随路由器的**设备名称**（Web 系统概览/基本设置页），路由器侧改名自动跟随；主设备名固定「系统概览」不变，手动改过的名字不覆盖。 |
| **分组对齐 Web 菜单** | 实体按 iKuai OS 4.0 Web 一级菜单分组（系统概览／监控中心／网络配置／策略中心／系统管理／扩展服务／日志告警／终端监控）；实体 ID 与 unique_id 不受影响。 |
| **V4 增值端点降级** | 密码档才有的 V4 增值端点，在老固件或纯令牌档下自动降级为不可用，不影响其它功能。 |
| **重启与长任务** | 重启通过「一次性重启计划」实现，约 1 分钟后生效；固件升级和备份是长耗时操作，按钮只负责触发，结果看「固件更新状态」传感器。 |
| **隐私** | 所有通信仅发生在局域网内。凭据保存在 Home Assistant 本机的配置存储（`.storage/core.config_entries`，明文 JSON），不会发送到别处；请像保护路由器密码一样保护 HA 的配置目录。 |

<a id="支持范围"></a>
## 📊 支持范围

**✅ 已实测**（固件 `4.0.315-alpha x64` 与 `4.0.318-alpha`，均复测通过）

| 项目 | 要求 / 实测 |
| :-- | :-- |
| Home Assistant | **2026.8** 及以上（子设备依赖 `DeviceInfo.via_device_id`，更早的版本上子设备实体无法注册；实测 **2026.12.2**） |
| iKuai 固件 | **4.0 及以上**——OpenAPI v4 在 3.x 及更早版本上不存在 |
| 认证方式 | 管理账号密码（推荐，完整读写）；OpenAPI 令牌（只读） |
| 实测环境 | 双 WAN PPPoE，49 台有线终端，无无线网卡 |

> 老固件（V3）上新增能力安全降级：端点不支持的实体显示不可用，不影响既有功能。**测过其它固件欢迎[提 issue](https://github.com/MarcPolaris/iKuai-Router/issues) 告诉我版本，我把表补上。**

<a id="安装"></a>
## 📦 安装

**环境要求**：Home Assistant ≥ 2026.8

**Marketplace（推荐，2026.11 及更新）**

Home Assistant 2026.11 起，HACS 已被内置的 **Marketplace（应用市场）** 取代。本仓库不在默认目录中，需要按链接添加：

1. **设置 → Marketplace → 右上角「从链接添加」**。
2. 粘贴 `https://github.com/MarcPolaris/iKuai-Router`，内容类型选「集成」。
3. 打开仓库页面，点 **安装**。
4. 若提示需要重启，从「修复」里重启，再到 **设置 → 设备与服务** 添加集成。

从 HACS 升级过来的用户无需操作——升级到 2026.11 或更新版本时，已安装内容和自定义仓库会自动迁移。

<details>
<summary>Home Assistant 2026.10 及更早（HACS）</summary>

1. HACS → 右上角 ⋮ → **自定义存储库** → 添加 `https://github.com/MarcPolaris/iKuai-Router`，类别选**集成**。
2. 搜索 **iKuai Router** 并安装。
3. 重启 Home Assistant。

</details>

**手动安装**：把 `custom_components/ikuai_router` 整个目录复制到 HA 配置目录的 `custom_components/` 下，重启。手动安装不会收到更新通知。

<a id="集成选项"></a>
## ⚙️ 集成选项

**添加集成**：设置 → 设备与服务 → 添加集成 → iKuai Router

| 配置项 | 默认值 | 说明 |
| :-- | :-- | :-- |
| 路由器地址 | — | 例如 `192.168.2.1`，只填 IP，不带协议 |
| 管理员账号 / 密码 | — | 推荐，与路由器 Web 管理页相同，完整读写 |
| OpenAPI 令牌 | 空 | 可选，只读接入；密码和令牌至少填一个 |
| 校验 SSL 证书 | 关 | 自签证书请保持**关闭** |

**令牌怎么拿**：路由器后台 → **系统设置 → 账户设置 / 爱快云** → 新建 API 令牌。令牌是一串 Base64 样式的字符，只显示一次，创建后立刻复制保存。

**条目三点菜单 → 重新配置**：路由器换了 IP、或管理账号密码改了，不用删掉集成重新添加。在这里改地址 / 账号 / 密码 / 令牌后提交即可（会重新连接验证、自动识别 HTTPS/HTTP），原有实体 ID 与历史数据全部保留。

进入 **设置 → 设备与服务 → iKuai Router → 配置** 可调整：

| 选项 | 默认值 | 说明 |
| :-- | :-- | :-- |
| 追踪的终端 | 空 | 多选在线终端，只有被选中的才生成 `device_tracker` |
| 手动添加终端 | 空 | 逗号分隔的设备名或 MAC，用于补录当前不在线的设备 |
| 为追踪终端生成速率/在线实体 | 关 | 每个终端 +3 个实体 |
| 离线宽限 | 2 分钟 | 短暂掉线不立刻变 `not_home`，避免自动化抖动 |
| 轮询间隔 | 15 秒 | 主间隔：三档未单独设置时的兜底值 |
| 系统/接口/存储刷新间隔 | 60 秒 | 系统状态、网口、存储、固件检查等慢变数据 |
| 终端/流量刷新间隔 | 15 秒 | 终端在线、速率、流量等实时数据 |
| 日志/事件刷新间隔 | 30 秒 | 日志与事件拉取 |
| CPU / 内存 / 磁盘告警阈值 | 85 / 90 / 90 % | 超过即对应二元传感器置位 |

> 轮询为**三档分时**：各档按各自间隔采集，未到间隔复用上一轮缓存，心跳取三档最快值；系统档建议保持默认 60 秒，别设得过低，否则慢变数据会白白加重路由器负担。
>
> 令牌 / 账号密码等**登录方式的变更**在集成卡片的「重新配置」入口完成（带连接校验），选项页不再涉及。

<a id="实体清单"></a>
## 🔍 实体清单

实体按设备分组，子设备通过 `via_device_id` 挂在主设备下。下表按 iKuai OS 4.0 Web 一级菜单组织，下列明细来自参考环境（2 个 WAN、1 个 LAN、1 块硬盘、无无线）。

| 分组 | 实体与说明 |
| :-- | :-- |
| **系统概览**（主设备） | **综合健康分**（0-100，来自路由体检，与 Web 显示完全一致；属性带最后体检时间、异常项数、体检明细、固件构建日期/架构/企业版等，未体检过时 unknown）。运行时长、在线终端数、连接数、上传/下载速度、WAN IP、今日总流量（属性带**终端流量排行 TOP20**，声明 DATA_SIZE，可切 k/M/G）。Web「在线连接状态」：TCP / UDP 连接数、有线 / 无线终端。Web「WLAN 健康概览」：AP 总数（属性带在线/离线 AP、2.4G/5G 分布、健康分布、高干扰/高负载 AP）。每 WAN「链路质量」：实时时延（属性带抖动、丢包率），WAN 口数量随配置自动增减。每 lan/wan 接口：实时速率、累计上传/下载、连接数、IPv4 地址、在线时长、线路状态（vnet 等虚拟口留在网络配置）。 |
| **监控中心** | CPU 使用率、内存使用率、累计上传/下载。全局连接数、全局上传/下载速率、累计上传/下载。流量最高应用（属性带 **10 类应用流量分布**）、今日分流连接数。二元传感器：CPU 高负载、内存高占用。事件：终端上下线。 |
| **网络配置** | DHCP 服务（已启用服务端数，属性带租约/静态绑定明细）、IPv6 租约数、静态绑定数量、静态路由数、路由表条目数。每物理网口一个链路二元传感器（速率/双工/MAC 在属性里）；vnet 等虚拟口的速率/连接数/IPv4 也在这一组。在线 AP 数（有无线 AP 才出现）。 |
| **策略中心** | 全局 MAC 访问控制模式（黑/白名单选择器）、每条 MAC 规则一个开关（路由器上增删后自动增删）。「非绑定 MAC 禁止上网」「智能流控」对应 Web「策略中心 → ARP防护 → ARP绑定」。终端类型数、规则统计、UPnP 映射数、端口映射数。**端口映射开关与明细**：每条映射一个开关（即时生效），「端口映射数」属性带全部规则明细，增删后开关自动增删。防火墙状态（只读）。「拉黑输入的 MAC」「删除输入的 MAC」按钮配合 MAC 输入框使用。 |
| **系统管理** | 固件版本、**固件更新**（原生 update 实体：有更新时亮起、查看更新说明、一键安装与进度；安装会等刷机走完并提醒重启生效）、固件更新状态、最新备份、硬件信息（CPU 型号，属性带核心/主板/内存/硬盘/PCI）、双机热备状态、磁盘（有硬盘时）、CPU 温度、日志分区空间不足二元传感器。原有「检测固件更新 / 开始固件升级」按钮与「固件更新状态」传感器保留不变。 |
| **扩展服务**（密码档 + iKuai OS 4.x） | 最近测速下载（属性带各 WAN 口上下行）+ **发起线路测速**按钮（自动挑有 IP 且正常的 WAN 口，跳过异常口）。SNMP 服务状态、健康检测状态。 |
| **日志告警** | 告警数量、日志统计（系统日志条数，属性带拨号/终端日志条数与最近明细）、消息中心事件（对齐 Web「日志告警」：用户日志/功能日志/系统日志/消息通知/告警信息）。 |
| **终端监控**（有追踪终端时才出现） | 每个追踪终端一个 `device_tracker`，来源为路由器，状态 `home` / `not_home`。属性对齐爱快后台终端详情：IP、MAC、厂商、终端类型、设备型号、主机名、连接类型（Wi-Fi / 以太网）、频段、SSID、信号强度、上级设备、实时上下行速率、累计流量、连接数、备注、认证账号。可在「实体设置 → 高级」里挂一个区域。勾选「为追踪终端生成速率/在线实体」时另有速率传感器和在线二元传感器。 |

**按钮**：重启路由器 · 重拨 WAN · 检测固件更新 · 开始固件升级 · 备份配置 · 拉黑输入的 MAC · 删除输入的 MAC · 发起线路测速 · 路由体检

<a id="自动化示例"></a>
## 🤖 自动化示例

**服务**

| 服务 | 用途 |
| :-- | :-- |
| `ikuai_router.get_traffic_ranking` | 当日终端流量排行（`limit`，默认 100） |
| `ikuai_router.get_protocol_stats` | 单终端协议分布 |
| `ikuai_router.get_offline_history` | 最近下线的终端 |
| `ikuai_router.add_mac_rule` / `delete_mac_rule` | 增删 MAC 访问控制规则 |
| `ikuai_router.block_client` | 封禁终端，`minutes` 到点自动解封 |
| `ikuai_router.unblock_client` | 解除本集成添加的封禁 |
| `ikuai_router.call_api` | 直接调用任意 OpenAPI 路径（探索未封装接口） |
| `ikuai_router.wake_on_lan` | 经路由器向局域网设备发魔术包（密码档） |

`block_client` 只在**黑名单模式**下可用：白名单模式下「封禁」会变成放行，服务会直接报错阻止。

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

<a id="日志与排查"></a>
## 🩺 日志与排查

日志统一带 `custom_components.ikuai_router` 前缀。排查时开启调试日志：

```yaml
logger:
  logs:
    custom_components.ikuai_router: debug
```

| 现象 | 原因 | 处理 |
| :-- | :-- | :-- |
| 提示「当前令牌没有这项权限」 | 部分接口按 API 账号授权；参考环境里 `/system/upgrade:check` 返回 `403 / code 1002` | 去路由器给该账号放开权限；「检测固件更新」会静默退化为重读已知固件状态 |
| 实体 ID 是 `sensor.ikuai_4_0_315_cpu_usage` 这种拼音 | HA 用本地化后的实体名生成 `entity_id`，中文界面得到拼音 ID | 在界面上重命名实体即可 |
| 追踪的手机在 home / not_home 之间反复跳 | iPhone 对每个 Wi-Fi 轮换私有 MAC 地址 | 给该 SSID 关掉「私有无线局域网地址」，或把新 MAC 加进追踪列表 |
| 固件升级后失效 | OpenAPI 路径和传统接口会话流程在大版本间可能变化 | 反馈时附固件版本与失败路径的 `ikuai_router.call_api` 输出 |
| 没有无线实体 | 无线实体只在检测到 AP 时创建 | 软路由无射频不会生成，属正常情况 |
| 点升级 / 备份按钮后没立刻完成 | 两者是长任务，按钮只负责触发 | 看「固件更新状态」传感器确认结果 |

<details>
<summary>协议要点（供开发者参考）</summary>

1. 主路径：`/Action/call`，管理账号密码登录、`sess_key` 会话认证，提供与 Web 管理页一致的完整读写。
2. 可选只读路径：`/api/v4.0/...`，Bearer 令牌认证；集成先试 HTTPS，跟随 302 重新探测真实协议与端口。
3. 固件版本与设备名取自 `monitoring/system` 的 `sysinfo.verinfo`，升级后自动刷新，不会停留在首次配置时的版本号。

</details>

<a id="文档与更新"></a>
## 📚 文档与更新

- [更新日志 CHANGELOG](CHANGELOG.md)
- Marketplace / HACS 会为本仓库创建一个 update 实体，新版本出现在 **设置 → 更新** 中并附带发布说明；更新集成后需重启 Home Assistant 生效。
- 卸载：Marketplace 打开仓库页面，右上角三点菜单 → **卸载**；若集成仍在配置中，先在 **设置 → 设备与服务** 删除条目，或直接选「删除并卸载」。

<a id="反馈与交流"></a>
## 💬 反馈与交流

- 🐛 **Bug / 固件适配**：[提交 Issue](https://github.com/MarcPolaris/iKuai-Router/issues)
- ⭐ **觉得好用**：点一个 Star，让更多人发现这个项目

<a id="致谢与免责"></a>
## 🙏 致谢与免责

- [PraxiGEN/ha_ikuai_connect](https://github.com/PraxiGEN/ha_ikuai_connect) — OpenAPI v4 字段映射与端点梳理
- [dscao/ikuai](https://github.com/dscao/ikuai) — 传统接口登录流程与开关定义
- 本项目是上述两个项目的衍生作品，署名见 [`LICENSE`](LICENSE)，按 [MIT](LICENSE) 发布。
- 本项目为非官方项目，与爱快网络无关，也未获其背书；商标归各自所有者所有，不提供官方支持。
- 固件升级后接口可能变化；重启、固件升级等控制操作会让网络中断，请自行备份路由器配置、选择合适时间点，使用风险自负。

---

<p align="center"><sub>如果这个项目对你有帮助，欢迎点一个 ⭐ Star</sub></p>

<p align="center"><a href="#爱快路由器">⬆ 回到顶部</a></p>
