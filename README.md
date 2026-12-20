# Hanakara

面向日语歌曲的 Windows 桌面卡拉 OK 工作台：导入歌词、音频和视频，完成注音、自动打轴、逐音校对、模板渲染和视频导出。工程、媒体和设置都保存在本机。

> 当前版本：**v0.0.4.2**<br>
> 平台：Windows 10 / 11 x64<br>
> 许可证：MIT（第三方组件见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）
>
> 文档：[更新日志](CHANGELOG.md) · [完整使用说明](docs/使用说明.md) · [GitHub Releases](https://github.com/limengansaski/Hanakara/releases)

## 功能

| 步骤 | 能力 |
|---|---|
| ① 导入歌词 | 在线多源搜词（QQ 音乐 / 网易云音乐 / 酷狗音乐 / LRCLIB）与本地歌词导入；支持逐字 YRC / 增强 LRC、自动回填原词 / 翻译 / 逐字轴，单语 / 双语、多页歌词、LRC 时间戳与繁简转换 |
| ② 注音 | 本地 / 在线注音（OpenAI 兼容接口）；内置 JMdict 轻量词表，可下载完整词表；参考歌词、逐行校验、手动编辑与预渲染审查（居左 / 居中 / 居右） |
| ③ 自动打轴 | MiliKara / FA-Kara 双引擎；LRC 软锚点；人声分离或导入人声；问题音节预览与对齐方式 |
| ④ 编辑时轴 | 波形 / 频谱、指数 ±30 dB 垂直缩放（`0.03×–32×`）、逐音 `\k` 调整、平移时轴、轨道样式字体预览、试听、快捷键与 Aegisub 式播放控制；双击字幕行自动滚动定位 |
| ⑤ 应用模板 | Aegisub Karaoke Templater 双层模板；歌词样式组与歌词页解耦绑定；Intro 倒计时；歌手演唱追踪与编辑；翻译 / 特效 / 歌手工具面板；实时视频预览 |
| ⑥ 压制导出 | NVENC / AMD AMF / CPU 三引擎 + FFmpeg 烧字幕；AV1 / HEVC / H.264、VBR / CBR；自定义音轨编码；一次输出原唱 / 伴奏 MKV，支持封面与标签命名 |

### 项目与素材

- 新建项目支持本地视频、图片一图流和 YouTube 链接（网络视频需要 `yt-dlp`）。
- 图片一图流：选择图片和音频，自动从音频标签填充歌名 / 歌手 / 专辑，按音频时长生成 1920×1080 / 30fps 源视频；画面为模糊铺底加左侧圆角封面，所选图片同时作为项目封面。
- 图片一图流会自动启用音乐播放器叠加（标题 / 歌手 / 专辑 / 进度），叠加终点跟随素材时长。
- 本地视频导入后会自动抽取封面；工程和媒体副本保存在本机项目目录。

### 样式与预览

- 设置页集中管理歌词样式组、功能性样式与模板参数；样式管理器提供样式库套用、样式组绑定及项目内样式编辑。
- 歌词样式组与歌词页解耦：样式组可独立创建、复用，工程内按歌词页绑定；应用模板前会拦截未绑定样式的非空歌词页。
- 样式创建与样式组预览支持 1920×1080 / 60fps、可编辑测试文本、K1/K2 交错与翻译逐字渐变，并支持硬件编码、分组加载和双击独立查看。
- 模板页右侧提供「翻译 / 特效 / 歌手」工具面板：应用翻译、入场渐变、歌手演唱追踪与「编辑歌手显示」；视频画布支持在窗口内双击放大与还原。
- 模板参数弹窗提供 1080p 动态循环预览：K1/K2 双层交错、注音逐字扫色、翻译与多歌手预览、三背景缓存秒切、暂停/继续及双击放大。
- 自定义预览文本支持 `{汉字|假名}` 注音语法；界面统一 Miuix 动效，右键菜单中文化并配线性图标。
- 新建样式默认字体为 Microsoft YaHei，并预留字体包扩展接口。

### 通用编辑

- 标题栏「编辑」菜单提供撤销 / 重做 / 剪切 / 复制 / 粘贴 / 查找 / 替换；查找替换作用于当前页文本框，支持 `Ctrl+F` / `Ctrl+H`。
- 工程级全局撤销 / 重做支持跨阶段恢复并自动跳转到对应页面。

### 全局设置

- **常规与硬件**：默认注音与自动打轴配置、人声分离、GPU 设备、硬件解码等。
- **① 歌词搜索**：搜索平台开关、默认搜索源、每源上限、导入与清洗选项。
- **⑤ 样式与模板**：歌词样式组、功能性样式、模板参数。
- **歌手管理**：全局歌手库搜索、别名与配色编辑、批量导入 / 导出与合并。
- **⑥ 压制与导出**：默认编码器、编码、码率模式与质量、封面 / 音轨开关、标签快捷选入。

## 下载

- Windows x64 便携版发布包见 [GitHub Releases](https://github.com/limengansaski/Hanakara/releases)。
- 下载 `Hanakara-v*-win64.zip`，解压后运行 `Hanakara.exe`。发布包带有 `portable.flag` 时，数据保存在同目录 `data\`。

## 环境要求

### 发布版

- Windows 10 / 11 x64
- [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) 与 `ffprobe` 在 `PATH` 中（用于音频处理、波形、预览与压制）

### 运行源码

- Windows 10 / 11 x64
- Python **3.11**（开发与打包验证使用 3.11.7）
- [FFmpeg](https://www.gyan.dev/ffmpeg/builds/) 与 `ffprobe` 在 `PATH` 中

### 可选 / 外部工具

| 功能 | 需要 | 是否随仓库 / 发布包 |
|---|---|---|
| ③ 自动打轴（MiliKara）、人声分离 | [MiliKara v1.3+ 便携包](https://github.com/BilyHurington/MiliKara) | 否 / 否 |
| ③ 自动打轴（FA-Kara） | 外部 Python 3.10+，安装 torch / torchaudio / janome / nltk / pyphen / pykakasi / pypinyin / librosa | 是 / 是（外部依赖需自行安装） |
| ⑤ 应用模板 | [aegisub-cli](https://github.com/Myaamori/aegisub-cli) + 已内置的 automation 脚本 | aegisub-cli 否 / 是；automation 是 / 是 |
| ⑥ 压制导出 | [NVEncC](https://github.com/rigaya/NVEnc) + NVIDIA GPU（推荐）；FFmpeg（CPU / AMD AMF 编码与烧字幕） | NVEncC 否 / 是；FFmpeg 否 / 否 |
| 网络视频下载 | [yt-dlp](https://github.com/yt-dlp/yt-dlp) | 否 / 否 |

放置路径和下载说明见 **[tools/README.md](tools/README.md)**。没有对应外部工具时，相关步骤不可用，其余步骤仍可使用。

## 快速开始

```powershell
git clone https://github.com/limengansaski/Hanakara.git
cd Hanakara

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -r requirements.txt

python main.py
```

如果 PowerShell 禁止执行激活脚本，可在当前窗口临时放开：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
```

## 打包

```powershell
pip install -r requirements-build.txt

# 目录版（启动快，推荐）
.\build.ps1
dist\Hanakara\Hanakara.exe

# 单文件版（启动慢 3–8 秒）
.\build.ps1 -OneFile
```

打包脚本会自动生成 `Hanakara.spec`（不入库），并在重建前保留 `dist\Hanakara\data` 中的旧数据。

打包后自检（不弹窗，返回 0 表示运行时与内部资源完整）：

```powershell
dist\Hanakara\Hanakara.exe --self-test
```

## 测试

```powershell
python -m unittest discover -s tests
python main.py --self-test
```

## 数据与隐私

- 默认数据目录：`%LOCALAPPDATA%\Hanakara`
- 便携模式：在程序目录放 `portable.flag`，数据写入程序目录下的 `data\`
- 也可用环境变量 `KARA_DATA` 指定数据目录
- 工程、歌词、视频、样式库和设置都只保存在本机
- 在线注音需要用户自行填写 OpenAI 兼容接口的 Base URL、模型和 API Key；**API Key 以明文保存在本机 `settings.json` 中**

## 仓库结构

```text
Hanakara/
├─ main.py                 # 入口
├─ core/                   # 业务层：歌词、注音、对齐、分离、渲染、数据
├─ ui/                     # PySide6 界面、主题与自绘控件
├─ resources/              # 图标、示例歌词、K1/K2 模板、JMdict 轻量词表
├─ tools/
│  ├─ fa_kara/             # 内置 FA-Kara 源码（MIT）
│  ├─ automation/          # Aegisub automation 脚本（BSD 等）
│  ├─ separate_stems.py    # MiliKara 人声分离 helper
│  ├─ README.md            # 外部工具下载与放置说明
│  └─ （NVEncC / aegisub-cli 需按说明自行准备，不入库）
├─ docs/                   # 使用说明与截图
├─ tests/                  # 核心 / UI 回归测试
├─ LICENSES/               # 第三方许可全文
├─ .github/workflows/ci.yml
├─ build.ps1               # PyInstaller 打包脚本（spec 自动生成）
├─ requirements.txt
├─ requirements-build.txt
├─ CHANGELOG.md
├─ THIRD_PARTY_NOTICES.md
└─ LICENSE
```

完整功能说明、快捷键和开发记录见 [docs/使用说明.md](docs/使用说明.md)。

## 已知限制

- 仅支持 Windows；exe 未做代码签名，首次运行可能触发 SmartScreen。
- MiliKara 的对齐模型和 MMS_FA 模型均为**非商业**许可，使用前请确认用途。
- FA-Kara 引擎需要 ② 注音完整，否则会拒绝运行。
- ⑤ / ⑥ 依赖外部工具，缺失时页面会显示未就绪。
- 当前版本为 v0.0.4.2，接口和工程格式仍可能变化。

## 第三方与许可

Hanakara 自身代码以 [MIT License](LICENSE) 发布。第三方组件与许可详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

- 仓库内置：FA-Kara 源码（MIT）、Aegisub automation 脚本、JMdict 轻量词典（CC BY-SA 4.0）。
- 运行依赖：PySide6、NumPy、opencc-python-reimplemented。
- 外部工具：MiliKara、NVEncC、aegisub-cli、FFmpeg、yt-dlp 及 MMS_FA 模型需按各自许可自行准备。

本项目与 MiliKara、FA-Kara、Aegisub、rigaya/NVEnc、OpenCC 等上游项目无隶属关系。
