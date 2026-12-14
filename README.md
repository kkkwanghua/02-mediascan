# 媒体素材质量检测工具 (MediaScan)

版本: `1.6.0`

快速检测视频坏帧、花帧、短促黑场闪烁、撕裂帧/过度交错、静默截断，以及独立录音 WAV/BWF 文件截断与多轨数字零中断等问题的专业工具，内置离线 FFmpeg 与离线 IINA 播放器。

## 特性

- 🖥️ **三页签图形界面**: 「视频手动扫描」+「视频自动监控」+「音频检测 (WAV)」，三套流程相互隔离，均支持人工复核闭环、右键菜单播放/跳转与报告导出
- 🎧 **专业录音 WAV/BWF 全片检测**: 校验 RIFF/RF64 容器物理截断、FFmpeg 全片无损 `s32le` 解码与时长一致性、智能中途绝对数字零中断（自动排除全程未录音空轨、高亮多轨同步中断）以及可选数字爆音/坏块白噪检测
- 🎬 **离线内置 IINA + 异常时间码跳转**: 内置 `player_packages/IINA.zip`，无网电脑自动离线解压（本机已装优先复用），右键一键跳转至异常点前 2 秒播放，详情窗口支持逐点跳转
- ⏱️ **可配置单条扫描时长**: 视频扫描支持 `1-90` 分钟（默认 `5` 分钟）或「全片不限」，并自动校验静默提前截断（EOF）
- 📦 **离线自包含 FFmpeg**: 内置 `ffmpeg_packages/` 静态压缩包，首次运行自动解压到用户缓存目录，断网、无 Homebrew、只读 `.app` 均可直接运行
- 🛡️ **进程安全隔离**: 严格按实例跟踪自身启动的 `ffmpeg`/`ffprobe` 进程组，停止扫描/监控或退出程序不会误杀其他任务或系统内其他 FFmpeg 进程

## 快速开始

```bash
# 启动图形界面（推荐：自动选择 Tk 8.6+ Python 并支持内置离线 FFmpeg）
./start.sh

# 或直接运行
python3 media_checker_ui.py
```

**首次启动说明:**
- 若系统未安装或未找到本地 `ffmpeg`/`ffprobe`，程序会自动从 `ffmpeg_packages/` 离线解压到用户缓存目录：
  - macOS: `~/Library/Caches/MediaScan/ffmpeg/`
- 配置文件、自动监控历史记录、人工复核状态统一保存在用户应用数据目录：
  - macOS: `~/Library/Application Support/MediaScan/`

详细安装说明: [INSTALL_GUIDE.md](INSTALL_GUIDE.md) | 界面操作说明: [GUI_GUIDE.md](GUI_GUIDE.md)

## 命令行使用

```bash
# 检查单个文件（默认扫描前 5 分钟）
python3 media_checker.py video.mp4

# 递归扫描目录，每条最多扫描 15 分钟
python3 media_checker.py /path/to/media -r --max-scan-minutes 15

# 全片扫描（不限时长）并生成报告
python3 media_checker.py /path/to/media -r --max-scan-minutes 0 -o report.txt

# 均衡档位 + 8 线程并发 + JSON 输出
python3 media_checker.py /path/to/media -r -w 8 --scan-profile balanced -j
```

### 参数说明

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `-r, --recursive` | 递归扫描子目录（自动忽略隐藏目录与 NAS 系统目录） | 关闭 |
| `-w, --workers` | 并发工作线程数 | `4` |
| `--scan-profile` | 扫描档位：`turbo`（仅关键帧）/ `fast`（跳B帧）/ `balanced`（全帧均衡）/ `full`（深度） | `fast` |
| `--ffmpeg-threads` | 单进程 FFmpeg 线程数（默认按 CPU 核心数与并发数自动分配） | 自动 |
| `--max-scan-minutes` | 单条扫描时长上限（`1-90` 分钟，`0` 表示全片不限） | `5` |
| `--issue-abort-threshold` | 严重问题次数达到阈值后提前中断 | `10` |
| `--use-gpu` | 启用 GPU 硬件解码（失败自动回退 CPU） | 关闭 |
| `-o, --output` | 报告输出文件路径 | 标准输出 |
| `-j, --json` | 输出 JSON 格式结果 | 关闭 |

返回值：`0` 表示全部通过，`1` 表示存在问题文件或执行失败。

## 支持格式与检测内容

- **视频格式**: `.mp4`, `.mov`, `.avi`, `.mkv`, `.mxf`, `.wmv`, `.flv`, `.webm`, `.m4v`
  - 坏帧 / 解码硬错误（解码错误、无效数据、损坏、丢帧、封装头缺失、码流损坏、文件截断）
  - 静默截断 / 提前 EOF 中断检测（比对实际解码时间码与预期扫描时长）
  - 短促黑场闪烁与撕裂帧 / 过度交错检测（保持高防误报阈值，不因长黑屏/遮镜头误报）
- **音频格式（独立 WAV 检测页 / CLI `--media-type audio`）**: `.wav`, `.bwf`（单文件兼容 `.aif/.aiff/.flac/.mp3/.m4a/.aac`）
  - RIFF / RF64 / BW64 文件头与物理大小截断校验
  - 全片无损 `s32le` PCM 解码与时长一致性校验
  - 中途绝对数字零中断检测（自动排除全程未启用空轨，高亮多轨同步中断）
  - 可选数字爆音 / 满幅跳变坏块检测

## 打包为 macOS `.app`

```bash
./build.sh
```

优先使用 PyInstaller (`媒体素材检测工具.spec`)，未安装 PyInstaller 时自动调用内置纯标准库打包器 `scripts/build_standalone.py` 生成 `dist/媒体素材检测工具_v1.5.0.app`。

## 运行测试

```bash
python3 -m unittest discover -s tests -v
```

## 版本记录

### v1.6.0 (2026-12-14)
- **新增独立「音频检测 (WAV)」标签页（手动模式）**: 专为录音机 `.wav` / `.bwf`（含 4GB+ RF64 与多轨 Poly WAV）设计，全片扫描容器截断、解码硬错误、时长提前中断、智能中途/多轨绝对数字零中断（自动排除全程空轨）及可选数字坏块爆音，复核与报告闭环与视频保持一致。
- **内置离线 IINA 与异常时间码跳转**: 新增 `player_packages/IINA.zip` 离线打包与自动解压机制（优先复用本机 `/Applications/IINA.app`），右键菜单支持「使用 IINA 跳转异常点播放 (-2s)」与「从头播放」，详情弹窗支持选择任意异常时间码跳转；移除列表双击播放，播放入口统一收口至右键菜单。
- **视频检测精准补强（零误报）**: 新增实际解码时间码与预期时长的静默截断校验，补齐 `unexpected eof` / `truncated` / `moov atom not found` / `invalid nal unit` 等硬错误关键词，不放宽黑屏/画面阈值。
- **精简扫描状态栏**: 视频手动、视频监控与音频页状态栏不再堆砌截断文件名，改为清晰的并发路数与平均进度汇总（完整文件名保留在下方实时日志中）。

### v1.5.0 (2026-12-11)
- **新增可配置单条扫描时长**: 支持在界面（手动/监控双模式）和命令行设置 `1-90` 分钟（默认 `5` 分钟）或「全片不限」，自动记忆配置，并在进度栏、详情弹窗和导出报告中明确标注扫描范围与是否截断。
- **扫描速度全面优化**:
  - `FAST` 默认档位启用 `-skip_frame noref`（跳过非参考 B 帧，保留全部 I/P 参考帧）、移除 `metadata=print` 管道开销（改为解析 `idet` stderr 汇总行）、跳过音轨/字幕/数据轨（`-an -sn -dn`），并按多核 CPU 智能扩展并发度与控制每进程 `-threads`，实测 4K H.264/HEVC 批量吞吐提升 **35%–75%**。
  - 新增 **`极速 (TURBO)`** 仅关键帧初筛档位（`-skip_frame nokey`），Long-GOP 素材可提速 **5–15 倍**；界面新增并发数选择与 GPU 硬件解码开关。
- **实时进度、倍速与日志显示升级**: 接入 FFmpeg 实时时间码与倍速回调，手动/监控模式实时显示当前处理素材、进度百分比、倍速/吞吐（MB/s）、预计剩余时间（ETA），手动模式新增可拖动实时日志面板。
- **新增检测档位切换、单文件选择与 macOS 原生拖放**: 界面支持选择 `TURBO` / `FAST` / `BALANCED` / `FULL` 档位、手动模式支持单文件选择、工具栏新增「重置监控历史」，手动模式与自动监控路径栏均支持纯标准库 macOS 原生拖放文件夹/视频文件（无需 `tkinterdnd2`）。
- **修复严重崩溃与误杀风险**:
  - 修复人工审核路径中调用不存在 `_build_file_state` 方法导致的 `AttributeError` 崩溃。
  - 彻底移除 `pkill -9 -f ffmpeg`，改为按实例跟踪并终止各自子进程组，防止误杀系统内其他 FFmpeg 进程或跨标签页互相干扰。
  - 修复后台线程直接操作 Tkinter 控件/变量与非法输入导致的线程安全崩溃，全部改为 `Queue` 主线程派发。
  - 修复被中断扫描的文件误判为通过并永久写入监控历史的问题。
- **重构流式解析引擎**:
  - 消除 `DefaultSelector` 文件描述符泄漏、`\r` 进度行阻塞超时失效及 `MAX_CHUNKS` 截断问题。
  - 过滤 FFmpeg 输入头行，避免文件名含 `corrupt` 等关键字引发误报；正常长黑场与单帧 `tout` 不再误触发提前中断；捕获最近进度时间码。
  - 调整滤镜顺序将 `idet` 置于 `scale` 之前；修复 `ffprobe` 遇到 `N/A` 或内嵌封面流 (`attached_pic`) 时的解析错误。
  - 修复 CLI `scan_directory` 未启用 `workers` 并发的问题。
- **只读 `.app` 与持久化安全**:
  - 离线 FFmpeg 解压路径迁至用户缓存目录（macOS `~/Library/Caches/MediaScan/ffmpeg`），配置/监控历史/复核记录迁至用户数据目录并改用原子写文件，兼容只读 `.app` 挂载。
  - 修复 `start.sh` 误卡系统 `ffmpeg` 检查与 macOS Tk 8.5 闪退问题；补充完整 `unittest` 自动化测试套件。

### v1.4.1 (2026-04-10)
- 问题素材右键菜单新增「打开方式」，支持系统默认、QuickTime、IINA、VLC、MPV 及自定义播放器。

### v1.4.0 (2026-04-10)
- 新增人工审核闭环（标记通过/问题、编辑备注、审核筛选与持久化），停用冻结帧误报逻辑，优化列表宽屏显示。

### v1.3.5 (2026-04-03)
- 统一双模式问题素材列表，支持双击播放、右键查看详情与在文件夹中显示。

### v1.3.4 (2026-04-03)
- 自动监控新增文件稳定静置检测、大文件动态并发与超时调节、诊断 JSON 导出。

完整历史见 [CHANGELOG.md](CHANGELOG.md)。

## License

MIT
