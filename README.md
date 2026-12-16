# 熄屏助手 (ScreenNap)

> Windows 笔记本的「熄屏但后台继续跑」小工具：屏幕黑下来，下载、编译、挂机任务和远程连接照常在线，回来动一下鼠标就恢复。

- **单文件 exe（约 9.5MB）**，下载即用，不用装 Python 或运行库
- **Win10 1809+ / Win11（64 位）**；开源、免费、**无联网、无遥测**
- 两种熄屏方式：**遮屏保活**（免驱动、免管理员）与 **隐私屏**（面板真断电，内置开源虚拟显示驱动）
- 3 秒倒计时：白色圆环平滑收拢（约 60fps 逐帧重绘），倒计时内再点圆钮 / 按 `Esc` 取消
- 熄屏期间不会进「连接待机」：后台进程不被冻结、网络不断、**不锁屏、不要 PIN**
- 竖版紧凑界面：高度跟随内容自适应（空记录时只有一行占位，日志变多自动长高，最多 4 行）
- 原生 DPI 感知：按物理像素绘制，4K / 200% 缩放下文字与矢量图形超采样抗锯齿不发糊；小屏 + 高缩放自动收一点比例以免超出屏幕

![界面预览](preview.png)

## 下载与运行

1. 到 [Releases](../../releases) 下载最新压缩包（`熄屏助手_vX.Y.Z.zip`）
2. 解压后双击 `熄屏助手.exe`。压缩包内容：
   - `熄屏助手.exe`：单文件主程序（虚拟显示驱动已内嵌）
   - `使用说明.txt`：面向用户的纯文本说明（程序内点「使用说明」也显示同一份）
   - `第三方许可.txt`：第三方组件与许可原文
3. 建议先核对 `SHA256SUMS.txt` 里的校验值

### 首次运行提示（重要）

本程序**未购买商业代码签名证书**，从网上下载后 Windows 可能提示「Windows 已保护你的电脑」（SmartScreen）：

- 点「**更多信息**」→「**仍要运行**」
- 若仍被拦截：右键 exe → 属性 → 勾选「解除锁定」→ 确定
- 杀毒软件偶有误报（PyInstaller 打包程序常见），把 `熄屏助手.exe` 加入信任即可
- 不放心可先核对 SHA256，或按下方「从源码构建」自行打包

## 两种熄屏方式

| 方式 | 做法 | 面板断电 | 后台继续跑 | 需要装驱动 / 管理员 | 切换耗时 |
|---|---|---|---|---|---|
| **遮屏保活**（默认） | 全屏纯黑覆盖 + 背光压到最暗 + 持续持有点亮请求 | 否（背光最暗） | 是 | 否 | 立刻 |
| **隐私屏** | 桌面输出切到虚拟屏，物理屏退出活动显示、面板无信号断电 | **是** | 是 | 是（首次一步安装，约 1 分钟） | 1~3 秒（会闪一下） |

两种方式都不会让系统进入连接待机，因此**不会断网、不会挂起后台进程、不会锁屏要 PIN**。

- 「隐私屏」首次使用时会弹窗提示安装随包的虚拟显示驱动（开源 Virtual Display Driver 25.7.23，MIT，SignPath 签名，UMDF 用户态驱动）——只弹一次管理员确认。
- 驱动设备节点 `Root\MttVDD`，平时不启用时对系统无任何影响；可随时用 `熄屏助手.exe --uninstall-vdd` 卸载。

## 实测数据（同一台 S0 现代待机机型）

| 指标 | 粗暴关屏 | 遮屏保活 | 隐私屏 |
|---|---|---|---|
| 进程心跳缺口 | 冻结 22.4 秒 | 无 | 无 |
| 期间网络探测 | 9/9 失败 | 15/15 成功 | 正常 |
| 面板是否断电 | 是 | 否（最暗） | **是** |
| 后台继续跑 | 否 | 是 | 是 |
| 锁屏 / 要 PIN | 会 | 不会 | 不会 |

## 使用

1. 双击 `熄屏助手.exe`
2. 选「熄屏方式」：要面板彻底黑 → **隐私屏**；只想屏幕暗下来 → **遮屏保活**
3. 点白色圆形「熄屏」按钮开始 3 秒倒计时：白色圆环随剩余时间平滑收拢，数字每秒递减；倒计时内再点一次圆钮或按 `Esc` 取消
4. 需要时拨动「熄屏前最小化窗口」开关（默认开）
5. 「保持系统不睡眠」建议选「直到我回来」，离开多久都不休眠
6. 回来时动一下鼠标或按任意键，立刻恢复屏幕与显示配置

### 可选设置

- **保持系统不睡眠**：`15 / 30 / 60 / 120 / 300 分钟`、`直到我回来`、`不干预（只熄屏）`
- **熄屏前最小化窗口**：熄屏前把已打开的窗口最小化，唤醒后回到桌面（不会恢复窗口）
- **运行记录**：记录关键操作、唤醒、会话是否被系统锁定等；空时只显示一行「暂无记录」，日志变多自动长高，超过 4 行在框内滚动

### 键盘操作

| 位置 | 按键 |
|---|---|
| 圆钮 | `Enter` / `Space` 触发熄屏；倒计时中触发即取消 |
| 分段按钮 | `←` / `→` 切换熄屏方式 |
| 下拉框 | `↑` / `↓` / `Enter` 展开或选择，`Esc` 关闭 |
| 开关 | `Space` / `Enter` 拨动 |
| 全局 | `Tab` 在控件间移动焦点，`Esc` 取消倒计时 |

## 工作原理

### 为什么「粗暴关屏」会让后台停摆

现代待机（Modern Standby / S0）机型没有传统的 S3 睡眠：**屏幕一灭就进入连接待机**——CPU 停摆、后台进程被冻结、网络断开，回来还要 PIN 解锁。所以直接把屏幕关掉，下载/编译/挂机任务全停。

### 遮屏保活

不真正关闭显示器，而是让系统相信屏幕一直在工作：

- 一个无边框、置顶、全屏纯黑窗口覆盖画面
- WMI 把背光亮度压到 0
- 独立 `Keeper` 线程持续调用 `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)` 持有点亮/运行请求

系统不进入连接待机 → 后台全速运行、网络不断。代价是背光没有完全断电（已在最暗）。

### 隐私屏

- 用 `SetDisplayConfig` 把显示拓扑切到虚拟显示适配器（**只应用、不写入系统显示配置数据库**，`SDC_APPLY` 不含 `SDC_SAVE_TO_DATABASE`）
- 物理屏退出活动显示列表、收不到信号，面板真正断电
- 系统始终认为有显示器在工作，后台照常运行
- 唤醒 / 退出时恢复原拓扑并重新启用物理屏；重启后系统配置未被改写，必定自动恢复

### 锁屏相关

- 两种方式都不进入连接待机，正常不会触发锁屏
- 若机器的电源选项把「离开后恢复时要求登录」(CONSOLELOCK) 设成了 1，仍可能要求登录：可用 `熄屏助手.exe --fix-lock` 设为 0（`--undo-lock` 还原为 1，均需管理员）
- 屏幕保护程序的「恢复时显示登录屏幕」、组策略等也会导致锁屏，与本程序无关

## 安全兜底

- 任何键鼠操作立即恢复屏幕与显示配置
- 程序退出 / 崩溃自动恢复（`on_close` + `atexit` 双保险）
- 启动自检：上次异常退出若物理屏未启用，会自动恢复显示
- 隐私屏的显示拓扑不写数据库 → 重启必定恢复
- 万一仍卡黑屏：按 `Win+P` 选「仅电脑屏幕」，或直接重启

## 命令行参数

| 参数 | 说明 |
|---|---|
| `--selftest` | 只验证 Win32 调用链路与保活请求，不真的熄屏；结果写入 `%TEMP%\screennap_selftest.log` |
| `--fix-lock` | 将电源策略「离开后恢复时要求登录」(CONSOLELOCK) 的交流/直流值设为 0（需管理员） |
| `--undo-lock` | 将 CONSOLELOCK 恢复为 1（需管理员） |
| `--install-vdd [目录]` | 安装随包虚拟显示驱动（需管理员；目录可选，默认用内置解包目录） |
| `--uninstall-vdd [目录]` | 卸载虚拟显示驱动（需管理员） |

## 配置

设置保存在 `%APPDATA%\ScreenNap\config.json`：

```json
{
  "hold_idx": 5,
  "minimize": true,
  "mode": "black"
}
```

- `hold_idx`：保持不睡眠选项索引（0–6，对应 `HOLD_CHOICES`）
- `minimize`：熄屏前是否最小化窗口
- `mode`：`black`（遮屏保活）或 `privacy`（隐私屏）

## 从源码运行与构建

环境要求：

- Windows 10 1809+ / Windows 11（64 位）
- Python 3.10 64 位（其他 3.9–3.12 版本未专门验证）
- `pip install pillow pyinstaller`

直接运行（开发/调试）：

```bat
python screennap.py
python screennap.py --selftest
```

打包单文件 exe（在源码根目录执行，cmd 语法）：

```bat
pyinstaller --noconfirm --onefile --windowed --name "熄屏助手" ^
  --icon build\app.ico ^
  --add-data "vdd_bundle;vdd_bundle" ^
  --add-data "第三方许可.txt;." ^
  --exclude-module ssl --exclude-module _ssl --exclude-module _hashlib ^
  --exclude-module PIL._avif --exclude-module PIL.AvifImagePlugin ^
  --exclude-module PIL.WebPImagePlugin --exclude-module PIL._webp ^
  --exclude-module PIL.ImageCms --exclude-module PIL._imagingcms ^
  --exclude-module PIL._imagingft ^
  --exclude-module xml --exclude-module email --exclude-module pydoc ^
  --exclude-module unittest --exclude-module asyncio --exclude-module distutils ^
  --exclude-module setuptools --exclude-module pkg_resources --exclude-module tarfile ^
  screennap.py
```

- 上面一组 `--exclude-module` 排除本程序用不到的大模块（AVIF/WebP 编解码、FreeType、ImageCms、SSL 等），可把单文件 exe 从约 17MB 压到约 9.5MB；不排除也能正常运行。
- `build/app.ico` 与 `icon_data.py` 由 `python make_icon.py` 生成（纯标准库绘制，仅需在改动图标时运行）。
- 打包完成后可运行 `dist\熄屏助手.exe --selftest` 校验 Win32 链路。

## 项目结构

```
screennap/
├─ screennap.py          # 主程序（Tk 界面 + ctypes Win32 + Pillow 超采样绘制）
├─ icon_data.py          # 内嵌窗口图标的 base64 数据（由 make_icon.py 生成）
├─ make_icon.py          # 纯标准库生成图标 app.ico 与 icon_data.py
├─ build/
│  └─ app.ico            # 应用图标（打包用）
├─ vdd_bundle/           # 随包虚拟显示驱动（MIT，SignPath 签名，约 1MB）
│  ├─ MttVDD.inf
│  ├─ MttVDD.dll
│  ├─ mttvdd.cat
│  ├─ devcon.exe         # 微软设备安装命令行工具（安装/卸载驱动用）
│  └─ vdd_settings.xml
├─ README.md
├─ LICENSE               # MIT
├─ 使用说明.txt           # 用户向纯文本说明（随 exe 分发）
├─ 第三方许可.txt         # 第三方组件许可原文
├─ preview.png           # 界面预览图
└─ 发布/                 # 发布物料与成品（exe、压缩包、校验值）
```

## 兼容性与已知限制

- 仅支持 Windows 10 1809+ / Windows 11（64 位）；需要原生 DPI 感知
- 「遮屏保活」依赖 WMI 调背光，是笔记本背光场景；外接显示器场景建议用「隐私屏」
- 「保持系统不睡眠」到期后会恢复正常电源策略（选「直到我回来」则保持到你回来）
- 合盖动作由电源选项决定（默认睡眠）；要合盖继续跑：控制面板 → 电源选项 → 选择关闭盖子的功能 → 不采取任何操作
- 隐私屏首次需安装虚拟显示驱动；更新显卡/芯片组驱动前建议先 `--uninstall-vdd`，更新完再装回
- 隐私屏切换时会闪屏 1~3 秒；若极端情况下卡黑屏，按 `Win+P` 选「仅电脑屏幕」或重启
- 无代码签名，SmartScreen 可能拦截（见上文）

## 第三方组件与许可

本程序以 MIT 许可免费提供，可自由使用、修改与分发（见 [LICENSE](LICENSE)）。发布包还包含：

| 组件 | 许可 | 说明 |
|---|---|---|
| Virtual Display Driver 25.7.23 | MIT | 随包内置，隐私屏时安装；SignPath Foundation 签名，UMDF 用户态驱动 |
| Microsoft `devcon.exe` | Microsoft 许可 | 安装/卸载驱动用命令行工具 |
| Python / Tcl/Tk | PSF License / BSD 风格 | 运行环境（打包进 exe） |
| Pillow | HPND License | 界面矢量图形超采样渲染 |
| PyInstaller | GPLv2（附打包例外） | 打包工具 |

完整许可与声明见 [`第三方许可.txt`](第三方许可.txt)。

## 更新记录

| 版本 | 要点 |
|---|---|
| v2.5.1 | 主视觉改固定布局框：圆钮与状态文字列坐标固定，状态/倒计时切换不再移位 |
| v2.5 | 界面紧凑回滚：小号暗蓝开关、行距收紧、圆钮+状态成组居中、记录区按行数 1→4 行自适应、窗口高度跟随内容 |
| v2.4 | 控件统一：分段/下拉/开关 4px 微圆角扁平化、右缘对齐、状态字号加大、光晕收敛、空记录占位 |
| v2.3 | 自绘分段按钮与下拉框（4px 圆角、窗内浮层菜单）、扁平矩形开关 |
| v2.2 | 倒计时改用高精度计时（修复帧间隔抖动）、渲染与打包优化（exe 17.4MB→9.5MB） |
| v2.0 | 墨蓝界面 + 白色圆钮、Pillow 超采样抗锯齿、高 DPI 适配 |

更早版本见 `releases` 页面。
