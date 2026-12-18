# Clash 订阅全节点并发真实测速工具

直接调用本机 Clash Verge Rev 的 `verge-mihomo.exe` 内核，为每个节点创建独立本地端口，实现**全节点并发真实下载测速**（测的是真实下载带宽，而非仅 TCP 延迟）。测速在独立内核实例中运行，**不会切换或干扰你当前正在使用的 Clash 节点**。

## 功能特点

- **真实下载测速**：通过节点实际下载测速文件，统计峰值速度与平均速度（MB/s、Mbps）。
- **高并发**：多端口并发架构（默认 128 并发，延迟正常的节点优先测），全局共享 `SSLContext` 并复用 HTTP 客户端连接池；节点较多时自动分批（每批 64 个）启动内核。
- **独立隔离**：使用临时目录和独立端口（19200+），测速过程不修改 Clash Verge 配置。
- **延迟测试**：通过 mihomo API 测量节点延迟（默认最多 24 并发、4 秒超时）。
- **结果保留**：按订阅独立缓存测速结果，切换订阅再切回时自动恢复，进行中的测速自动续接。
- **一键切换节点**：点击结果行的「切换」按钮，通过命名管道直接切换正在运行的 Clash 订阅与节点（自动备份并更新配置）。
- **在线更新订阅**：一键拉取最新订阅配置，校验有效后才覆盖本地文件（自动备份），同步剩余流量信息；当前激活订阅自动热重载。
- **Web UI**：自动列出 Clash Verge 订阅及剩余流量，支持实时进度、延迟/速度排序、导出 CSV。

## 环境要求

- Windows 10 / 11
- Python 3.9+
- 已安装并运行 [Clash Verge Rev](https://github.com/clash-verge-rev/clash-verge-rev)（用于读取订阅、切换节点，并提供 `verge-mihomo.exe` 内核）

## 安装与启动

```bash
git clone https://github.com/<your-name>/clash-speedtest.git
cd clash-speedtest
pip install -r requirements.txt
```

启动方式任选其一：

- 双击 `run.bat`
- 或执行：

```bash
python scripts/launch.py
```

启动后浏览器自动打开 `http://127.0.0.1:8766`。如果服务已在运行，再次启动只会打开页面。

## 配置说明（config.yaml）

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `speedtest.max_concurrency` | `128` | 最大并发下载测速数 |
| `speedtest.first_byte_timeout_sec` | `5.0` | 连接/首包超时，超时自动切换备用下载源 |
| `speedtest.profiles.fast` | 10MB / 15 秒 | 快速档（默认） |
| `speedtest.profiles.standard` | 20MB / 15 秒 | 标准档 |
| `speedtest.profiles.deep` | 50MB / 15 秒 | 深度档 |
| `speedtest.download_urls` | Google CDN → Cloudflare → GitHub | 主源失败时按顺序尝试备用源 |
| `kernel.delay_timeout_ms` | `4000` | 延迟测试超时（毫秒） |

达到字节上限或时间上限任一条件即停止该节点测速。多档位数值可在 `config.yaml` 中自行调整。

## 工作原理

1. 从 Clash Verge 的 `profiles.yaml` / 订阅文件读取节点，合并主配置中的 DNS、IPv6、嗅探等网络设置。
2. 为每个节点生成一个 `mixed` listener（`127.0.0.1:19200+`），在独立临时目录启动 `verge-mihomo.exe`。
3. 先通过 mihomo API 测延迟，再通过各节点本地端口并发真实下载，前端通过 SSE 实时展示进度。
4. 测速结束后自动关闭并清理临时内核。

## 常见问题

- **测速结果与看视频速度不一致？** 测速使用单连接下载，视频播放通常使用多连接且 CDN 路由不同；请用峰值速度作为单连接参考，不同测速源结果可能差异较大。
- **出现 `invalid REALITY short ID`？** 项目已使用带引号的 YAML 序列化，避免科学计数法外观的字符串（如 `4498e107`）被内核误解析为浮点数。
- **本机开着系统代理会启动超时？** 访问本地内核 API 的 HTTP 客户端均已设置 `trust_env=False`，不会经过系统代理。
- **切换节点不生效？** 确认 Clash Verge 正在运行；若使用服务模式且跨订阅切换失败，可先在 Verge 中激活目标订阅，或关闭服务模式后重试。

## 运行测试

```bash
pytest tests -q
```

## 打包绿色免安装版（可选）

```bash
python scripts/build_portable.py
```

产物位于 `ClashSpeedtest_Portable/ClashSpeedtest/`，可拷贝到其他 Windows 电脑使用（目标电脑仍需安装 Clash Verge Rev）。
