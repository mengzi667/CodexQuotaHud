# Codex 用量小窗

Windows 版 Codex App 的输入框底栏小窗。可查看周额度、使用速度、预计耗尽时间、Token 用量和重置卡。

## 界面示例

| Pro · 周额度 | Plus · 5 小时额度 |
| --- | --- |
| ![Pro 深色主题，显示周额度趋势](docs/pro-preview.png) | ![Plus 浅色主题，切换到 5 小时额度趋势](docs/plus-preview.png) |

截图使用示例数据。Plus 和 Pro 使用同一个安装包。

## 安装

适用 Windows 10 或 11 x64。使用小窗前请安装并登录 Codex App。

### 交给 Codex 安装

把这句话发给 Windows 上的 Codex。

> 请帮我从 GitHub 的 `mengzi667/CodexQuotaHud` 安装最新版 Windows 用量小窗。按发布页的步骤校验 SHA-256，然后安装并启动。

### 自己安装

- 从 [最新发布页](https://github.com/mengzi667/CodexQuotaHud/releases/latest) **复制 PowerShell 安装命令**并运行。命令会先校验安装包的 SHA-256，再解压并安装。
- 从同一发布页下载文件名以 `windows-x64.zip` 结尾的安装包，解压后**双击 `Install-CodexQuotaHud.cmd`**。手动下载时可用 `Get-FileHash -Algorithm SHA256 -LiteralPath "安装包路径"` 对照同一版本的 `.sha256` 文件。

安装器复用本机的 Python 3.12–3.14 x64。缺少合适版本时会尝试通过 WinGet 安装 Python 3.14。依赖安装到 `%LOCALAPPDATA%\CQHud` 里的独立环境，并校验 SHA-256。

安装完成后，打开 Codex App，点击输入框底栏的用量条查看详情。以后可双击 `Start-CodexQuotaHud.cmd` 启动小窗。系统托盘提供立即同步和退出。

## 用量口径

- 折叠时用余量条显示周额度，并显示重置和预计耗尽的日期与时刻。展开可查看账号今日累计、账号历史累计和近七天用量。
- 展开后，额度圆环下方显示各自的重置时间。Plus 账号返回有效的 5 小时额度时，面板会显示第二个圆环、趋势图切换和显示开关。Pro 账号显示周额度。
- 使用速度表盘以指针和数字显示每小时消耗的周额度，量程自动调整。趋势图旁的卡片按当前额度视图显示预计耗尽时间或重置时的预计剩余额度。
- 账号数据每两分钟向 Codex App Server 查询一次。服务端缺少某天的数据时显示「待同步」，有效的零仍显示为零。
- 周额度只在同一重置周期内累积采样。走势图从过去 24 小时画到重置，横轴使用等比例时间。测得至少 15 分钟且额度下降至少一个百分点时，可按短期速度预测，图例显示所用时间段。晚于重置的耗尽推算显示在图例中，依据是当前消耗速度持续且没有发生重置。
- 5 小时趋势覆盖当前 5 小时窗口，在同一周期内按近 1 小时的数据估算。切换趋势图时，右上角结论随对应额度更新。

## 本地取数

小窗通过 Codex 自带的后台进程和本地 `stdio` 查询账号。程序仅发送初始化、账号状态、额度和账号用量查询。独立窗口通过 Windows UI Automation 读取输入框、按钮和图像控件的位置，为原生上下文图标预留空间。输入框缺失或空位不足时，小窗自动隐藏。界面只加载随程序提供的本地资源。

本机应用目录 `%LOCALAPPDATA%\CodexQuotaHud` 保存额度样本、账号显示偏好和单实例锁。两种额度各有独立的历史文件。样本包含取数时间、额度百分比、重置时间与账号作用域哈希。

## 开发

```powershell
python -m unittest discover -s tests -v
python app.py --check
python build_release.py 0.2.2
```

`--check` 只报告字段是否可用。界面测试需要 Edge 和 Playwright。打包脚本按文件清单生成 ZIP 和 SHA-256，输出在 `dist`。
