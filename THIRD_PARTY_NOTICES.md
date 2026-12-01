# 第三方组件与许可

本仓库以 GPL-3.0-only 发布。以下组件随仓库或随运行环境分发，列出其版权与许可信息。
完整许可文本见各组件的说明目录。

## 随仓库分发的二进制

### libmpv（`bin/libmpv-2.dll`）

- 版本：mpv **0.42.0** + FFmpeg **9.0.2**，构建标识 `mpv v0.42.0+r27`
- 许可：**LGPL-3.0-or-later**
- 来源：<https://github.com/ales-drnz/libmpv-scripts>
  - commit：`49d1845eb1e135ab0650b561d79b00c7d445e105`
  - CI run：`45274829541`
  - release：`libmpv-r27`（<https://github.com/ales-drnz/mpv_audio_kit/releases>）
- SHA-256：`1B3D4A9711D03BB1E02C4DB784ACD1B56CAEC0512282EF8AB50F9A33638C0F66`
- 许可文本与组件清单：`bin/libmpv-licenses/`
  （含 mpv、FFmpeg、OpenSSL、libplacebo、libsmb2、xz、zlib、Mozilla CA 等）

该构建为音频专用、`-Dgpl=false`，不含 Rubber Band 与 FDK-AAC；用户可以用自行编译的
同接口 libmpv 替换 `bin/libmpv-2.dll`。

### FFmpeg（`bin/ffmpeg.exe`）

- 版本：FFmpeg **9.0.2**，音频专用静态构建
- 许可：**LGPL-2.1-or-later**
- 源码：<https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz>
- 构建脚本：<https://github.com/DerekYang2/ffmpeg-audio>
- 许可文本与构建配置：`bin/ffmpeg-licenses/`（含 LAME、Opus、Vorbis、Ogg、zlib）
- 本项目对其的使用方式为独立进程调用（转码 / 剪辑），不修改 FFmpeg 源码

## 运行环境依赖（不随仓库提供）

| 组件 | 许可 | 说明 |
|---|---|---|
| PySide6 / shiboken6 / Qt 6 | LGPL-3.0 / GPL-2.0 / GPL-3.0 | 界面与 QtMultimedia；通过 pip 安装或由打包器带入 |
| numpy | BSD-3-Clause | 可选，FFT 加速 |
| mutagen | GPL-2.0-or-later | 音频标签与内嵌封面读写 |
| onnxruntime | MIT | 音频分离推理（模型本身不随仓库分发） |
| Node.js | MIT | 在线音源桥接运行时；`bin/node/` 缺失时自动下载 |
| UVR-MDX-NET-Inst_HQ_3.onnx | 未随仓库分发 | 模型许可需单独确认，使用前请自行核对 |

## 未随仓库分发的第三方内容

- **洛雪（LX Music）userApi 音源脚本**：`tools/lx-source-bridge/sources/*.js`。
  这些脚本由不同作者发布，许可与使用条款各异，本仓库不包含、不分发。
  用户需自行提供合法取得的脚本，并遵守脚本作者许可与音乐平台服务条款。
- **音乐内容**：本仓库不包含任何音频文件或歌词内容。
- **UVR 音频分离模型**：见上表。

## 图标与界面素材

`assets/` 下的图标与界面素材由项目作者提供，除非文件内另有说明。
如果发现遗漏的第三方素材，请提交 issue 以便补充署名或替换。
