# Agan's Tool

vMix 导播工作台：项目管理 + 触发器助手 + 直播监控 + Stream Deck 联动，本机运行（`127.0.0.1:8765`），面向 Windows 上的 vMix 26。

> 这是一个**单机工具**：界面、vMix Web API、Stream Deck MCP、素材与预设备份都在同一台电脑上。
> 换到另一台电脑使用时，在那台电脑上再运行一份即可，两份互不干扰。

## 功能概览

- **项目管理**：扫描本地素材目录、同步到 vMix 输入；动态数据源（Excel/CSV 人名条）；音频混音；Stream Deck 按钮同步。
- **触发器助手**：用自然语言描述需求，AI 生成严格基于官方 488 个函数的触发器方案；「待部署清单」合并了清空 / 部署执行 / 提示；部署前自动备份当前预设、检查录制与推流状态；策略为**按输入源整批覆盖**并记录台账。
- **校对 / AI 复核**：先备份并保存当前 vMix 工程（`SavePreset`），再读预设 XML 做确定性校验，给出具体修改方法；AI 只读解释冲突与触发链可达性。
- **直播监控**：只读监控 vMix 状态、输入、转场、音频等；顶栏状态与 Stream Deck 即可直通。
- **Stream Deck**：通过本机 MCP（`127.0.0.1:29001`）同步按钮，支持图标刷新与音频路由。

## 环境要求

- Windows 10/11 64 位
- Python 3.11+（当前验证版本 3.13）
- vMix 26（开启 Settings → Web Controller，端口 `8088`，默认）
- Stream Deck + 本机 MCP 服务（`127.0.0.1:29001`，仅 Stream Deck 相关功能需要）

## 安装与启动

```bat
pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8765
```

或者双击 `启动工具.bat`（等价于上面命令）。也可以双击 `重建桌面快捷方式.bat` 在桌面生成一个「Agan's Tool」快捷入口，双击它会在服务未运行时自动后台启动并打开 <http://127.0.0.1:8765>。

## 首次配置

1. 把 `config.example/llm.json` 复制为 `config/llm.json`，填入你的模型 `api_key`（默认 DeepSeek 接口，可换 `base_url`/`model`）。
2. 打开 <http://127.0.0.1:8765>，在「项目管理」中选择素材目录并扫描；在「模型设置」里可以测试连接。
3. vMix 打开后，右上角出现「vMix 已连接 · 488 个函数」即就绪。触发器助手会自动读取 vMix 当前预设。

## 目录说明

```
app.py                     FastAPI 入口与全部 API
launch_dashboard.py        桌面快捷方式入口（确保服务在线并打开浏览器）
core/                      业务模块（触发器契约、部署、监控、音频、MCP、模型客户端等）
templates/index.html       前端页面
static/                    前端 JS / CSS / 图标
config/trigger_functions.json   官方函数清单（488 个，可随仓库分享）
config.example/llm.json    模型配置模板（不含密钥）
requirements.txt           Python 依赖
```

### 不会提交到仓库的本机数据（见 `.gitignore`）

| 路径 | 说明 |
| --- | --- |
| `config/llm.json` | 含 API key，**永不提交** |
| `config/deploy_copies.json` | 部署副本台账（含本机绝对路径、预设副本记录） |
| `config/sd_config.json` | Stream Deck 按钮选择（含设备 UUID） |
| `config/macros/` | 宏方案（含直播项目名、人名条） |
| `_preset_backups/`、`_backup_*/` | `.vmix` 预设备份 |
| `projects/`、`.icons/`、`.playlists/` | 素材、图标与播放列表缓存 |
| `*.log`、`*.vmix`、`__pycache__/` | 日志、预设文件、字节码 |

这些文件都是运行期在本机生成的，换电脑后不会跟仓库走；`config/` 里的私人配置文件按需手动拷贝或重新配置即可。

## 换电脑使用

1. `git clone` 本仓库。
2. `pip install -r requirements.txt`（或直接用安装包，如果后续提供了打包版本）。
3. 按「首次配置」填入 key、选择项目目录即可。vMix 与 Stream Deck 相关连接地址都是本机的 `127.0.0.1`，无需填写 IP。

## 安全说明

- 服务只监听 `127.0.0.1`，默认仅本机可访问。**不要直接把它暴露到公网**：接口没有登录鉴权，可以读盘、操作 vMix、调用模型额度。需要外网访问时，在前面加 HTTPS 反向代理 + 身份验证（或内网穿透的访问控制）。
- 不要在 issue、提交或截图里附带 `config/llm.json`、日志或 `.vmix` 预设内容。
