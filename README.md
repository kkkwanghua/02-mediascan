# 02-MediaScan

媒体素材质量检测工具（macOS），当前版本 **v1.6.0**。

面向影视前期与后期入库质检场景，支持视频批量扫描/自动监控与独立录音 WAV/BWF 全片检测；内置离线 FFmpeg 与离线 IINA 播放器，支持 macOS 原生拖放、人工审核闭环及异常时间码前 2 秒精准跳转回放。

## 主要功能

- 三页签独立工作流：「视频手动扫描」「视频自动监控」与「音频检测 (WAV)」相互隔离，停止任意任务或退出程序时仅终止对应实例的子进程组，绝不误杀系统内其他 FFmpeg 进程。
- 视频检测支持 `.mp4` / `.mov` / `.avi` / `.mkv` / `.mxf` / `.wmv` / `.flv` / `.webm` / `.m4v`，覆盖坏帧与解码硬错误（`error decoding` / `Invalid data` / `corrupt` / `missing frame` / `unexpected eof` / `truncated` / `moov atom not found` / `invalid nal unit`）、静默提前截断（EOF）、短促黑场闪烁及撕裂帧/过度交错；保持严格画面防误报策略，不因摄像长黑屏或遮盖镜头误报。
- 视频扫描支持 `1-90` 分钟单条时长上限（默认 `5` 分钟）或「全片不限」，提供 `TURBO`（仅关键帧）/ `FAST`（跳非参考 B 帧）/ `BALANCED`（全帧均衡）/ `FULL`（全分辨率深度）四档速度，并支持并发数调节与 GPU 硬件解码（失败自动回退 CPU）。
- 独立「音频检测 (WAV)」手动扫描页专为多轨录音设备 `.wav` / `.bwf`（支持 4GB 以上 RF64/BW64 与多轨 Poly WAV）设计，默认全片扫描：
  - 纯标准库校验 RIFF / RF64 容器头与物理大小一致性，抓尾部截断与未正常封包（`data` 区块为 0）。
  - FFmpeg 全片无损 `s32le` PCM 流式解码，校验解码硬错误与实际解码时长一致性。
  - 智能中途绝对数字零中断检测：自动识别并忽略全程未录音空轨，检出全轨全零空文件与有信号音轨中途突然掉零（最短阈值 `5-500ms` 可调，默认 `20ms`），自动汇总高亮多轨同步中断。
  - 可选数字爆音/坏块白噪检测开关（仅捕获极端满幅阶跃跳变，防止现场打板/拍手误报）。
- 内置离线 IINA 播放器（`player_packages/IINA.zip`）：优先复用本机 `/Applications/IINA.app`，未安装时自动用 `ditto` 离线解压至 `~/Library/Caches/MediaScan/player/IINA.app`；通过 `iina-cli --no-stdin --mpv-start=...` 支持跳转至异常时间点前 2 秒播放（同时兼容 VLC / MPV 跳转）。
- 审核交互统一收口至右键菜单（取消列表双击播放）：支持「使用 IINA 跳转异常点播放 (-2s)」「使用 IINA 从头播放」「打开方式」「查看素材问题详情」「标记通过/问题」「编辑审核备注」「在文件夹中显示」，详情弹窗支持选择任意异常时间码逐点跳转。
- 精简进度状态栏（不再显示截断文件名，完整文件名记录在下方实时日志面板），实时展示并发路数、倍速/吞吐（MB/s）与预计剩余时间（ETA）；自动监控模式支持文件大小与修改时间静置稳定后再入队。
- 配置文件、自动监控历史、人工审核记录以原子写入持久化至 `~/Library/Application Support/MediaScan/`；崩溃日志自动轮转写入 `~/Library/Logs/MediaScan/`；完全离线运行，兼容只读 `.app` 挂载。

## 目录结构

```text
02-mediascan/
├── README.md
├── CHANGELOG.md
├── INSTALL_GUIDE.md
├── GUI_GUIDE.md
├── FFMPEG_INSTALL.md
├── .gitignore
├── version.py                   # 统一版本号定义
├── media_checker.py             # 核心检测引擎与 CLI（视频 + WAV 音频，无 UI 依赖）
├── media_checker_ui.py          # 图形界面主程序（含离线 FFmpeg / IINA 管理与审核闭环）
├── drop_target.py               # macOS 原生拖放（ctypes + AppKit）
├── start.sh                     # 源码方式启动脚本（自动选择 Tk 8.6+ Python）
├── build.sh                     # 统一 macOS .app 构建入口
├── 媒体素材检测工具.spec          # PyInstaller 打包配置
├── icon_v1.1.icns               # 应用图标
├── ffmpeg_packages/             # 离线静态 FFmpeg / FFprobe 压缩包
├── player_packages/             # 离线 IINA 压缩包（IINA.zip）
├── scripts/
│   └── build_standalone.py      # 纯标准库自包含 .app 打包器（x86_64 / arm64）
├── tests/
│   └── test_media_checker.py    # 单元测试（纯标准库 unittest）
└── dist/                        # 构建产物目录（媒体素材检测工具_v*.app），未纳入版本库
```

## 使用

### 使用已构建 .app

构建产物 `dist/媒体素材检测工具_v1.6.0.app` 未提交到版本库，可在本地执行 `./build.sh` 重建，或从发布压缩包解压后直接运行（已内置 Python 运行时、Tk、离线 FFmpeg 与离线 IINA）。

### 源码方式

1. 确认 `ffmpeg_packages/` 已包含离线 `ffmpeg` 与 `ffprobe` 压缩包（或系统 PATH 中已安装）；如需离线播放器，确认 `player_packages/IINA.zip` 已就位。
2. 运行 `./start.sh`（自动优先选择带 Tk 8.6+ 的 Python 3，避免 macOS 系统 Python 3.9 闪退），或直接用带 Tk 8.6+ 的 Python 3 运行 `media_checker_ui.py`。
3. 切换至「视频手动扫描」「视频自动监控」或「音频检测 (WAV)」页签，拖入或浏览文件夹/单文件开始扫描，在问题列表中右键播放与审核。

### 命令行方式

```bash
# 视频单文件检测（默认扫描前 5 分钟）
python3 media_checker.py video.mp4

# 视频目录递归扫描，每条最多 15 分钟，均衡档位 + 导出报告
python3 media_checker.py /path/to/videos -r --max-scan-minutes 15 --scan-profile balanced -o report.txt

# 录音 WAV 目录递归全片扫描（自定义掉零阈值 20ms，输出 JSON）
python3 media_checker.py /path/to/wavs -r --media-type audio --min-dropout-ms 20 -j
```

常用参数：`-r` 递归目录、`-w` 并发数、`--scan-profile`（`turbo`/`fast`/`balanced`/`full`）、`--max-scan-minutes`（`1-90`，`0` 为全片）、`--use-gpu` 硬件解码、`--media-type`（`video`/`audio`）、`--min-dropout-ms` 音频掉零阈值（ms）、`--no-audio-glitch` 关闭爆音检测、`-o` 导出报告、`-j` 输出 JSON。返回码 `0` 表示全部通过，`1` 表示存在问题或执行失败。

## 构建 .app

使用统一脚本 `./build.sh`（优先使用 PyInstaller，未安装时自动回退至纯标准库 `scripts/build_standalone.py`），自动打包应用代码、Python/Tk 运行时、`ffmpeg_packages/`、`player_packages/`、原生 Mach-O C 启动器与 ad-hoc 签名：

```bash
# 一键构建当前架构自包含 .app
./build.sh

# 指定架构与 Python 运行时直接构建
python3 scripts/build_standalone.py --arch arm64 --python /path/to/python-arm64
python3 scripts/build_standalone.py --arch x86_64 --python /path/to/python-x86_64
```

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 版本记录

- **v1.6.0**：
  - 新增独立「音频检测 (WAV)」手动扫描页签与纯标准库多轨 PCM 检测引擎：支持 RIFF/RF64 容器物理截断校验、FFmpeg 全片无损 `s32le` 解码与时长一致性校验、智能中途绝对数字零中断检测（自动排除全程未录音空轨、高亮多轨同步中断）以及可选数字爆音/坏块白噪检测；CLI 新增 `--media-type audio` 等参数。
  - 新增离线内置 IINA 播放器（`player_packages/IINA.zip`）与时间码精准跳转：自动优先复用本机 IINA 或离线 `ditto` 解压，支持右键「使用 IINA 跳转异常点播放 (-2s)」及详情弹窗逐点跳转。
  - 审核交互优化：取消问题列表双击播放，将所有播放操作统一收口至右键菜单；精简视频手动、视频监控与音频页状态栏，去除截断文件名堆砌。
  - 视频检测零误报补强：新增静默截断/提前 EOF 校验（对比实际解码时间码与预期扫描时长），补充纯底层硬错误关键词，保持现有黑屏/画面阈值不变。
- **v1.5.0**：
  - 新增可配置单条扫描时长（`1-90` 分钟或「全片不限」）、`TURBO` 仅关键帧档位、并发数选择、GPU 硬件解码开关、单文件选择与 macOS 原生拖放（`drop_target.py`）。
  - 优化 `FAST` 默认档速度（`-skip_frame noref`、去除 `metadata=print` 管道开销、跳过非视频轨、按核数分配 `-threads`）；接入实时时间码、倍速/吞吐（MB/s）、ETA 与可分栏实时日志面板。
  - 稳定性与工程治理：移除 `pkill` 改为按实例进程组隔离终止；全部 UI 更新改由线程安全队列主线程派发；重构流式输出解析消除 FD 泄漏与 `\r` 阻塞；修复 `_build_file_state` 崩溃与中断误判；离线 FFmpeg 与配置/历史/审核数据迁至用户缓存与数据目录并采用原子写入；补充 `unittest` 自动化测试与纯标准库 `.app` 打包器。
- **v1.4.1**：问题素材右键菜单新增「打开方式」，支持系统默认、QuickTime、IINA、VLC、MPV 及自定义播放器。
- **v1.4.0**：新增人工审核闭环（标记通过/问题、编辑备注、审核筛选与持久化）；停用冻结帧误报逻辑，收紧画面异常判定，优化列表宽屏与横向滚动条。
- **v1.3.5**：统一双模式问题素材列表字段与右键交互，基于 `Treeview item_id` 稳定映射结果对象。
- **v1.3.4**：自动监控新增文件静置稳定检测与大文件动态并发/超时调节，新增诊断 JSON 导出，过滤隐藏文件与 macOS `._*` 派生文件。
- 完整更新历史见 [CHANGELOG.md](CHANGELOG.md)。
