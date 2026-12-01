# 听雪（TingXue）

听雪是一个面向 Windows 的桌面音乐播放器：Python + PySide6 做界面，libmpv 做播放核心，
FFmpeg 负责音频转码与剪辑。项目原本是一个单窗口的本地播放器，后来逐步加上了在线音乐、
歌词、均衡器、频谱和音频工作台。

> 当前仓库是**源码仓库**：包含可运行的 Python 代码和两个运行时依赖
> （`bin/ffmpeg.exe`、`bin/libmpv-2.dll`），不包含用户数据、第三方音源脚本和 AI 模型。

## 主要功能

- 本地音乐播放：MP3 / FLAC / WAV / M4A / AAC / OGG / Opus / APE / WavPack / DSD 等
- 多播放列表（选项卡）、拖拽排序、循环 / 单曲 / 随机
- 10 段均衡器、左右声道平衡、动态音量均衡、起播淡入
- 无缝播放（gapless）
- 实时频谱（libmpv `pcm-tap-frame`，无抽头时自动静默降级）
- LRC 歌词、歌词搜索与替换、桌面歌词
- 封面显示与内嵌封面写入
- 音频工作台：波形、片段剪辑、音量调整、格式转换
- 在线音乐（可选）：需要自行提供合法的洛雪 userApi 音源脚本
- 音乐下载与本地缓存

## 运行环境

| 项 | 要求 |
|---|---|
| 系统 | Windows 10 / 11 x64 |
| Python | 3.13（3.11+ 理论可用） |
| 界面 | PySide6 6.12 |
| 可选 | numpy（没有则使用纯 Python FFT，自动降规格） |
| 播放核心 | `bin/libmpv-2.dll`（已随仓库提供） |
| 转码 / 剪辑 | `bin/ffmpeg.exe`（已随仓库提供） |
| 在线音乐 | `bin/node/node.exe` 缺失时自动下载；音源脚本需自备 |

## 快速开始

```bat
py -3.13 -m pip install PySide6
python main.py
```

也可以双击 `start.bat`（默认用 `pythonw` 无控制台启动；需要看报错时用 `start.bat console`）。

可选依赖：

```bat
py -3.13 -m pip install numpy
```

## 目录结构

```
core/       播放、播放列表、歌词、封面、缓存、桥接等后端模块
ui/         无边框窗口、播放器、列表、在线音乐、设置等界面
editor/     音频工作台（波形、剪辑、转换）
assets/     图标与界面素材
bin/        ffmpeg.exe / libmpv-2.dll 及各自的许可文本
tools/      lx-source-bridge（Node 桥接，音源脚本不随仓库提供）
tests/      探针与冒烟测试
docs/       FFmpeg 音频专用构建说明
main.py     程序入口
config.py   全局配置与常量
```

## 关于未包含的文件

| 文件 | 说明 |
|---|---|
| `bin/node/node.exe` | 约 81 MB，缺失时 `core/node_runtime.py` 会自动下载 |
| `models/*.onnx` | UVR 音频分离模型，体积大且许可需单独确认，不随仓库分发 |
| `tools/lx-source-bridge/sources/*.js` | 第三方音源脚本，许可与使用条款各异，不随仓库分发；见该目录 README |
| 运行时配置 / 日志 / 缓存 | 每台机器不同，已在 `.gitignore` 排除 |

## 构建

发布版使用 Nuitka Standalone + LTO 构建；`MusicPlayer.spec` 仅作为 PyInstaller 参考配方保留。
运行源码不需要构建步骤。

### CI 构建（GitHub Actions）

`.github/workflows/build.yml` 可手动触发，默认开启 LTO，产物为：

- `TingXue.exe`（Nuitka standalone 主程序）；
- `TingXue-Setup-<version>.exe`（Inno Setup 安装包，按当前用户安装，不注册文件关联）；
- 未配置 SignPath secrets 时，上传 `TingXue-unsigned` 和 `TingXue-Setup-unsigned`；
- 配置 `SIGNPATH_API_TOKEN`、`SIGNPATH_ORGANIZATION_ID`、`SIGNPATH_PROJECT_SLUG`、
  `SIGNPATH_SIGNING_POLICY_SLUG`、`SIGNPATH_ARTIFACT_CONFIGURATION_SLUG` 后：
  先签主程序，再签安装包；对应上传 `TingXue-signed` 和 `TingXue-Setup-signed`。
- 安装包签名使用独立的 `SIGNPATH_INSTALLER_ARTIFACT_CONFIGURATION_SLUG`。

构建依赖见 `requirements-build.txt`；首次验证流程时可把 `lto` 设为 `false` 以缩短时间。

## 下载与代码签名

Windows 构建发布在 GitHub Releases：

https://github.com/liruionly/TingXue/releases

Windows 发布包计划由 **SignPath Foundation** 提供免费代码签名。在审核通过前，
Release 中的 exe 为未签名版本；签名完成后会替换为已签名构建。

隐私说明见 [PRIVACY.md](PRIVACY.md)。

## 许可

本项目以 **GPL-3.0-only** 发布，完整文本见 [LICENSE](LICENSE)。

第三方组件、版权与许可文本见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；
libmpv 与 FFmpeg 的完整许可文本分别在 `bin/libmpv-licenses/` 与 `bin/ffmpeg-licenses/`。

## 免责声明

- 本仓库不包含任何音乐内容，也不提供音源脚本或破解服务；
- 在线音乐功能需要用户自行提供合法取得的音源脚本，并遵守相应平台的服务条款；
- 请仅对自己合法拥有的音频文件使用格式转换等功能，尊重版权。
