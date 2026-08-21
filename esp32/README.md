# ESP32 Collector 示例

本目录提供两个示例：

| 文件 | 用途 |
|---|---|
| `remote_env_simulator.ino` | 不依赖真实扫描结果，随机生成 Bluetooth / WiFi / Cell 数据并上传，适合联调 |
| `simulated_collector.py` | 在 Windows/Linux 上模拟 ESP32，启动时输入服务器、Device ID、Device Token，适合先验证完整链路 |
| `remote_env_collector.ino` | 使用 ESP32 BLE 扫描结果上传，适合真实采集 |

## Quick start

先启动服务端：

```powershell
uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
```

然后创建 `device` Token，并运行 Python 模拟 Collector：

```powershell
uv run python .\esp32\simulated_collector.py
```

实体 ESP32 的配置和烧录说明见后文。

服务端有两种 Token：

| Token | 用途 | WebSocket role |
|---|---|---|
| Consumer Token | Android ZhangVirtualEnv 客户端连接服务器、订阅设备数据 | `consumer` |
| Device Token | ESP32、Linux Collector 等数据源上传数据 | `collector` |

ESP32 **不能使用 Consumer Token**。每个数据源设备必须有一个单独的 Device Token，并且 Device Token 绑定一个固定的 `device_id`。

例如：

```text
Device ID: esp32-sim-001
Device Token: rev1_xxxxxxxxx
```

Token 可以轮换，但 `device_id` 不需要改变。

## 二、获取 ESP32 Device Token

### 方法 A：Dashboard 创建

1. 启动服务器：

   ```powershell
   uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
   ```

2. 在运行服务器的电脑上打开：

   ```text
   http://127.0.0.1:8000/
   ```

3. 在 Dashboard 的 **Create token** 区域填写：

   ```text
   Device ID: esp32-sim-001
   Device label: ESP32 Simulator
   ```

4. 点击 **Create device token**。

5. 页面会显示类似结果：

   ```json
   {
     "id": 2,
     "kind": "device",
     "device_id": "esp32-sim-001",
     "token": "rev1_xxxxxxxxxxxxxxxxx",
     "fingerprint": "xxxxxxxxxxxx"
   }
   ```

6. 将 `token` 原文复制到 ESP32 示例中的 `DEVICE_TOKEN`。

Token 原文只在创建响应中显示一次。丢失后不能从数据库恢复，只能禁用旧 Token 并重新创建。

### 方法 B：PowerShell 创建

在服务器项目目录执行：

```powershell
$body = @{
    kind = "device"
    device_id = "esp32-sim-001"
    label = "ESP32 Simulator"
} | ConvertTo-Json

Invoke-RestMethod `
    -Method Post `
    -Uri http://127.0.0.1:8000/api/tokens `
    -ContentType 'application/json' `
    -Body $body
```

保存响应中的：

```text
token
```

不要保存 `fingerprint` 代替 Token；fingerprint 只能用于识别 Token，不能用于认证。

## 三、先用 Python 模拟 Collector 验证

如果实体 ESP32 尚未准备好，可以直接运行：

```powershell
uv run python .\esp32\simulated_collector.py
```

程序会依次输入：

```text
Server WebSocket/HTTP URL
Device ID
Device Token
Upload interval seconds
```

例如：

```text
Server WebSocket/HTTP URL [ws://127.0.0.1:8000/ws]: ws://127.0.0.1:8000/ws
Device ID [esp32-sim-001]: esp32-sim-001
Device Token: rev1_xxxxxxxxx
Upload interval seconds [3]: 3
```

该模拟器会随机生成并上传 Bluetooth、WiFi、Cell 三类数据，不需要 WiFi 或 BLE 硬件，适合先验证 Python Server 和 Android Consumer。

## 四、ESP32 不能使用 127.0.0.1

`127.0.0.1` 表示“当前设备自己”。

因此：

```text
ESP32 端还必须将 `SERVER_HOST` 设置为运行 Python Server 的电脑局域网 IPv4 地址。
```

它不会指向运行 Python Server 的 Windows 电脑。

### 查找 Windows 局域网 IP

在运行服务器的 Windows 电脑执行：

```powershell
ipconfig
```

查找当前 WiFi 或以太网适配器的 IPv4 地址，例如：

```text
192.168.1.100
```

然后确保：

- ESP32 和 Windows 电脑连接到同一局域网；
- Windows 防火墙允许 TCP `8000` 入站；
- Python Server 绑定 `0.0.0.0`，不能只绑定 `127.0.0.1`。

启动命令：

```powershell
uv run python main.py --host 0.0.0.0 --port 8000 --db .\data\remote_env.sqlite3
```

ESP32 中配置：

```cpp
const char *SERVER_HOST = "192.168.1.100";
const uint16_t SERVER_PORT = 8000;
const char *SERVER_PATH = "/ws";
```

如果使用域名，则将 `SERVER_HOST` 设置为域名，不要包含 `http://` 或 `ws://`。

## 四、配置随机模拟器

编辑：

```text
esp32/remote_env_simulator.ino
```

修改：

```cpp
const char *WIFI_SSID = "你的WiFi名称";
const char *WIFI_PASSWORD = "你的WiFi密码";
const char *SERVER_HOST = "192.168.1.100";
const uint16_t SERVER_PORT = 8000;
const char *SERVER_PATH = "/ws";
const char *DEVICE_ID = "esp32-sim-001";
const char *DEVICE_TOKEN = "rev1_你的设备Token";
```

模拟器每隔约 3 秒上传三类数据：

```text
bluetooth
wifi
cell
```

每次上传会随机生成：

- 1~4 个 Bluetooth 设备
- 2~6 个 WiFi AP
- 1~3 个 LTE/NR 基站
- 独立的 Sequence
- 每条数据保留 `raw` 字段

这是协议联调数据，不是真实射频扫描结果。

## 五、编译和烧录

使用 Arduino IDE 或 PlatformIO，安装以下库：

- ESP32 Arduino Core
- ArduinoJson
- WebSockets by Markus Sattler / Links2004

选择对应的 ESP32 开发板，然后编译上传 `remote_env_simulator.ino`。

串口建议设置为：

```text
115200 baud
```

## 六、验证上传是否成功

### 1. 查看 Dashboard

打开：

```text
http://127.0.0.1:8000/
```

设备列表中应出现：

```text
esp32-sim-001
```

在线状态应为 `true`。

### 2. 查看 API

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/devices | ConvertTo-Json -Depth 10
Invoke-RestMethod http://127.0.0.1:8000/api/dashboard | ConvertTo-Json -Depth 10
```

应能看到：

- 设备在线
- `last_seen`
- `last_data`
- `latest_data`
- `data_messages` 持续增加

### 3. Android Consumer 订阅

Android 使用 Consumer Token 连接：

```json
{
  "type": "auth",
  "role": "consumer",
  "token": "consumer-token"
}
```

然后订阅：

```json
{
  "type": "subscribe",
  "device_id": "esp32-sim-001",
  "data_types": ["bluetooth", "wifi", "cell"]
}
```

ESP32 上传的数据会被服务器实时转发给 Android。

## 七、常见错误

### `invalid_token`

通常原因：

- ESP32 填的是 Consumer Token；
- Device Token 已被禁用或撤销；
- `DEVICE_ID` 与创建 Token 时的 `device_id` 不一致；
- Token 复制不完整。

### 设备列表没有 ESP32

检查：

- Python Server 是否使用 `--host 0.0.0.0`；
- `SERVER_HOST` 是否填写 Windows 局域网 IP；
- ESP32 与 Windows 是否在同一局域网；
- Windows 防火墙是否放行端口 `8000`；
- ESP32 串口是否显示 WiFi 已连接。

### Server 只显示 Consumer，没有数据源

Consumer Token 和 Device Token 是两套独立 Token。必须在 Dashboard 中使用 Device ID 创建：

```text
Create device token
```

不能点击普通的 `Create consumer token` 代替。
