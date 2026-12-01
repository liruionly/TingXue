# FFmpeg 无 FDK-AAC 音频专用静态构建需求清单

> 用途：交付给云端编译环境执行，产出可替换 `bin/ffmpeg.exe` 的 Windows x64 音频专用 FFmpeg。
> 目标版本：FFmpeg 9.0.2，LGPL 2.1+，静态单文件，无 FDK-AAC。
> 文档版本：2026-11-30

---

## 0. 一句话任务

编译一个 **Windows x64、音频专用、静态链接、LGPL、无 FDK-AAC** 的 `ffmpeg.exe`，保留现有音频编解码器/封装/滤镜，体积约 8～9MB，用于替换听雪音乐播放器随包的 `bin/ffmpeg.exe`。

---

## 1. 目标与范围

### 必须满足

- FFmpeg **9.0.2**
- Windows **x64**
- **静态链接**，单文件，不需要额外 DLL
- **LGPL 2.1+**
- **不启用 GPL**
- **不启用 nonfree**
- **不启用 FDK-AAC**
- 保留原生 AAC 编解码器（`aac` / `aac_latm`）
- 保留现有音频格式、封装和滤镜范围
- 体积目标：`ffmpeg.exe` 约 8～9MB，zip 约 4MB

### 不在范围内

- 不需要编译整个音乐播放器
- 不需要 Qt、Node、Python 应用依赖
- 不需要视频编解码（仅保留封面图 mjpeg/png/bmp 解码）
- 不需要 ffprobe、ffplay
- 不需要网络协议支持（`--disable-network`）

---

## 2. 参考实现

参考仓库：

```text
https://github.com/DerekYang2/ffmpeg-audio
tag: v9.0.2-1
```

参考文件：

- `Dockerfile`
- `build.ps1`
- `build.sh`
- `versions.sh`

注意：

- 该仓库**没有声明 LICENSE**，只能作为内部构建参考。
- 不要把它的脚本原样复制进公开仓库。
- 最终交付物只需要 `ffmpeg.exe`、`licenses/`、`BUILD.txt`，不需要交付构建脚本。

---

## 3. 构建环境

### 3.1 推荐方式

Linux x86_64（Ubuntu 22.04/24.04）+ Docker，交叉编译 Windows x64。

宿主/云端要求：

- x86_64 Linux
- 可联网下载源码与 llvm-mingw
- 磁盘预留 5GB
- 内存 2GB 以上
- 不需要 GPU、声卡、Windows、Visual Studio

### 3.2 容器内依赖

Ubuntu：

```bash
apt-get update && apt-get install -y --no-install-recommends \
  autoconf automake ca-certificates cmake curl file libtool make \
  nasm ninja-build pkg-config python3 xz-utils zip
```

### 3.3 交叉工具链

- llvm-mingw `20261006`
- 下载地址：

```text
https://github.com/mstorsjo/llvm-mingw/releases/download/20261006/llvm-mingw-20261006-ucrt-ubuntu-22.04-x86_64.tar.xz
```

- SHA256：

```text
5f9c6ed95b2d4bdb2869a488c5fd5857fbdabcf288a0aa3eb1da43f6a08d8ab4
```

- 解压到 `/opt/llvm-mingw`，并把 `/opt/llvm-mingw/bin` 加入 `PATH`。

需要的命令：

```text
x86_64-w64-mingw32-clang
x86_64-w64-mingw32-clang++
llvm-ar
llvm-ranlib
llvm-nm
llvm-strip
x86_64-w64-mingw32-windres
```

---

## 4. 源码依赖与校验

所有源码下载后必须核对 SHA-256。

| 组件 | 版本 | 下载地址 | SHA-256 |
| --- | --- | --- | --- |
| FFmpeg | 9.0.2 | https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz | `8c3850283eb25fa026482078a04051e0be17347b09ef81a0849bec15a96e002e` |
| LAME | 3.100 | https://downloads.sourceforge.net/project/lame/lame/3.100/lame-3.100.tar.gz | `ddfe36cab873794038ae2c1210557ad34857a4b6bdc515785d1da9e175b1da1e` |
| Opus | 1.5.2 | https://downloads.xiph.org/releases/opus/opus-1.5.2.tar.gz | `65c1d2f78b9f2fb20082c38cbe47c951ad5839345876e46941612ee87f9a7ce1` |
| libogg | 1.3.6 | https://downloads.xiph.org/releases/ogg/libogg-1.3.6.tar.xz | `5c8253428e181840cd20d41f3ca16557a9cc04bad4a3d04cce84808677fa1061` |
| libvorbis | 1.3.7 | https://downloads.xiph.org/releases/vorbis/libvorbis-1.3.7.tar.xz | `b33cc4934322bcbf6efcbacf49e3ca01aadbea4114ec9589d1b1e9d20f72954b` |
| zlib | 1.3.2 | https://github.com/madler/zlib/releases/download/v1.3.2/zlib-1.3.2.tar.gz | `bb329a0a2cd0274d05519d61c667c062e06990d72e125ee2dfa8de64f0119d16` |
| FDK-AAC | 2.0.3 | **不要下载** | **不要使用** |

构建顺序（静态库）：

```text
zlib → libogg → libvorbis → Opus → LAME → FFmpeg
```

FDK-AAC 从整个流程中移除。

---

## 5. 必须修改的内容

基于参考仓库 `build.sh`：

1. 删除 `build_fdk_aac()` 函数；
2. 删除主流程中的 `build_fdk_aac` 调用；
3. 删除 configure 参数 `--enable-libfdk-aac`；
4. 从 `--enable-encoder` 列表中删除 `libfdk_aac`，**保留 `aac`**；
5. 删除 `package()` 中复制 `FDK-AAC.txt` 的步骤；
6. 删除 `BUILD.txt` 生成逻辑里的 FDK 版本、源码地址、License 行；
7. 可选：增加 `--enable-filter=afade`（当前 UI 不使用，但以后可能用）。

关键点：

- 原生 AAC 解码：`aac`、`aac_latm` 保留。
- 原生 AAC 编码：`aac` 保留。
- `libfdk_aac` 只是额外编码器，当前应用代码从未调用它。
- 移除 FDK 不影响 AAC 播放、AAC/M4A 转换、其他音频格式。

---

## 6. FFmpeg configure 参数

在参考配置的基础上，去掉 FDK 后使用以下参数：

```bash
./configure \
  --prefix="$PREFIX" \
  --arch=x86_64 --target-os=mingw32 --enable-cross-compile \
  --cc=x86_64-w64-mingw32-clang \
  --cxx=x86_64-w64-mingw32-clang++ \
  --ar=llvm-ar --ranlib=llvm-ranlib --nm=llvm-nm --strip=llvm-strip \
  --windres=x86_64-w64-mingw32-windres \
  --pkg-config=pkg-config --pkg-config-flags=--static \
  --extra-cflags="-I$PREFIX/include" \
  --extra-ldflags="-L$PREFIX/lib -static" \
  --extra-version=audio \
  --disable-everything --disable-autodetect --disable-network \
  --disable-doc --disable-debug --disable-ffplay --disable-ffprobe \
  --disable-shared --enable-static --enable-w32threads \
  --enable-zlib --enable-libmp3lame --enable-libopus --enable-libvorbis \
  --enable-protocol='file,pipe' \
  --enable-filter='aformat,format,aresample,anull,null,acopy,copy,atrim,trim,asetpts,setpts,scale' \
  --enable-demuxer='aa,aac,ac3,aiff,ape,asf,caf,dsf,dts,dtshd,eac3,flac,iff,loas,matroska,mlp,mov,mp3,mpc,mpc8,ogg,tak,truehd,tta,vqf,w64,wav,wv,xwma' \
  --enable-decoder='aac,aac_latm,ac3,alac,ape,dca,dsd_lsbf,dsd_lsbf_planar,dsd_msbf,dsd_msbf_planar,eac3,flac,mlp,truehd' \
  --enable-decoder='mp1,mp1float,mp2,mp2float,mp3,mp3float,mpc7,mpc8,opus,vorbis,tak,tta,twinvq,wavpack' \
  --enable-decoder='wmalossless,wmapro,wmav1,wmav2,wmavoice,sipr,adpcm_ima_wav,adpcm_ms,pcm_*' \
  --enable-decoder='mjpeg,png,bmp' \
  --enable-parser='aac,aac_latm,ac3,dca,flac,mlp,mpegaudio,opus,vorbis,tak,mjpeg,png' \
  --enable-bsf='aac_adtstoasc,null' \
  --enable-encoder='flac,alac,aac,libmp3lame,libvorbis,libopus,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,png' \
  --enable-muxer='flac,mp3,ipod,mp4,mov,ogg,opus,wav,w64,matroska,matroska_audio,webm,adts,null' \
  --enable-filter='pan,showspectrumpic' \
  --enable-muxer='pcm_f32le,image2,image2pipe' \
  --enable-indev=lavfi \
  --enable-filter='aevalsrc,sine,anoisesrc,anullsrc,amerge,amix,volume'
```

禁止事项：

- 不要加 `--enable-gpl`
- 不要加 `--enable-nonfree`
- 不要加 `--enable-libfdk-aac`
- 不要加视频编解码库

---

## 7. 构建步骤

### 7.1 Docker 方式（推荐）

```bash
docker build -t ffmpeg-audio-build .
docker run --rm -v "$PWD:/work" -e BUILD_DIR=/tmp/build \
  ffmpeg-audio-build bash /work/build.sh x64
```

### 7.2 非 Docker 方式

按 `Dockerfile` 安装同样的包和 llvm-mingw，然后：

```bash
bash build.sh x64
```

### 7.3 产物目录

```text
dist/ffmpeg-9.0.2-audio-win-x64/
  ffmpeg.exe
  licenses/
  BUILD.txt
```

请把 zip 命名为：

```text
ffmpeg-9.0.2-audio-win-x64-nofdk.zip
```

---

## 8. 验收标准

> 如果云端只有 Linux，无法直接运行 Windows exe，至少完成静态检查；功能测试在 Windows 或 Wine 上做。

### 8.1 版本与许可

```powershell
ffmpeg.exe -version
```

要求：

- 版本包含 `9.0.2-audio`
- configuration 中没有 `--enable-libfdk-aac`
- 没有 `--enable-gpl`
- 没有 `--enable-nonfree`

### 8.2 编码器

```powershell
ffmpeg.exe -encoders | findstr /i "aac"
```

要求：

- 有原生 `aac`
- 没有 `libfdk_aac`
- 有 `libmp3lame`、`libvorbis`、`libopus`、`flac`、`alac`

### 8.3 解码器

```powershell
ffmpeg.exe -decoders | findstr /i "alac ape wavpack dsd tak tta truehd dts ac3"
```

要求全部存在。

### 8.4 滤镜

```powershell
ffmpeg.exe -filters | findstr /i "atrim amix volume pan showspectrumpic aresample"
```

要求全部存在；如果加了 afade，也检查 `afade`。

### 8.5 功能测试

```powershell
ffmpeg.exe -f lavfi -i "sine=frequency=440:duration=2" -c:a libmp3lame -b:a 128k test.mp3
ffmpeg.exe -f lavfi -i "sine=frequency=440:duration=2" -c:a aac -b:a 128k test.m4a
ffmpeg.exe -f lavfi -i "sine=frequency=440:duration=2" -c:a flac test.flac
ffmpeg.exe -f lavfi -i "sine=frequency=440:duration=2" -c:a libvorbis -b:a 128k test.ogg
ffmpeg.exe -v error -i test.m4a -f null -
```

要求：

- 四个文件都能生成
- 生成的 M4A 能重新解码
- 没有 `Unknown encoder` / `Filter not found`

### 8.6 产物检查

- `ffmpeg.exe` 为 PE32+ x86-64 静态程序
- 不需要附带任何 DLL
- exe 体积约 8～9MB；zip 约 4MB
- `licenses/` 包含：
  - FFmpeg LGPL 2.1
  - LAME LGPL
  - Opus
  - Ogg
  - Vorbis
  - zlib
- `BUILD.txt` 不含 FDK 行
- `BUILD.txt` 的 configuration 不含 `--enable-libfdk-aac`

---

## 9. 交付物

请返回：

1. `ffmpeg-9.0.2-audio-win-x64-nofdk.zip`
2. zip 的 SHA256
3. 构建日志
4. `ffmpeg -version` 输出
5. `-encoders` / `-decoders` / `-filters` 检查输出
6. `BUILD.txt` 和 `licenses/` 内容清单

---

## 10. 禁止事项

- 不使用带 FDK-AAC 的预编译 FFmpeg 直接改包
- 不启用 GPL / nonfree
- 不启用视频编解码（只保留封面图解码）
- 不删除原生 AAC 编解码器
- 不改变现有音频格式支持范围
- 不把参考仓库的构建脚本复制进公开仓库（该仓库未声明 LICENSE）
- 不使用 MSVC / Visual Studio 另起一套构建（与本清单不一致）

---

## 11. 风险与注意事项

1. **不要混淆现有二进制**：旧版 `bin/ffmpeg.exe` 是带 FDK 的版本，已备份到 `backup/ffmpeg-fdk-20261130/`；当前 `bin/ffmpeg.exe` 已替换为本次无 FDK 交付物。
2. **SourceForge 可能限速/断流**：LAME 下载失败时使用官方镜像，但 SHA-256 必须一致。
3. **GitHub 访问**：llvm-mingw 与 zlib 来自 GitHub；云端若无法访问，需要内网镜像。
4. **Linux 无法直接运行 Windows exe**：功能验收需要 Windows 或 Wine；否则至少完成静态检查。
5. **不要加视频库**：本构建是音频专用，加视频库会显著增大体积，也会引入额外许可与专利问题。
6. **LGPL 合规**：交付包保留 `licenses/` 与 `BUILD.txt`；源码地址必须可追溯。
7. **SignPath/开源场景**：本构建本身无 FDK，但应用包里的第三方音源脚本仍需另行处理，不要把它们混入 FFmpeg 交付物。

---

## 12. 应用侧替换步骤（构建完成后）

1. 备份现有 `bin/ffmpeg.exe` 和 `bin/ffmpeg-licenses/`。
2. 用新产物替换：
   - `bin/ffmpeg.exe`
   - `bin/ffmpeg-licenses/` → 新 `licenses/`
   - `bin/BUILD.txt`（如有）
3. 运行应用侧回归：
   - `tests/_probe_music_editor.py`
   - `tests/_probe_convert_hidden.py`
   - 实际转换：MP3 / M4A / FLAC / OGG / WAV
4. 确认 `ffmpeg -version` 不再出现 `--enable-libfdk-aac`。

---

## 13. 附录：与现有构建的差异

| 项目 | 现有构建 | 新构建 |
| --- | --- | --- |
| FFmpeg | 9.0.2 | 9.0.2 |
| 平台 | Windows x64 | Windows x64 |
| 链接 | 静态单文件 | 静态单文件 |
| AAC 解码 | 原生 `aac` / `aac_latm` | 相同 |
| AAC 编码 | 原生 `aac` + `libfdk_aac` | **仅原生 `aac`** |
| FDK-AAC | 有 | **无** |
| MP3/FLAC/OGG/Opus | 支持 | 相同 |
| ALAC/APE/WavPack/DSD 等解码 | 支持 | 相同 |
| 体积 | exe 约 8.2MB | 预计 8～9MB |
| 许可 | LGPL + FDK 特殊许可 | **纯 LGPL** |
| SignPath 适用性 | 不适用（FDK 非 OSI） | 适用（FFmpeg 部分） |

---

## 14. 交付记录（2026-11-30）

- 交付包：`ffmpeg-9.0.2-audio-win-x64-nofdk.zip`
  - 大小：3,598,854 字节
  - SHA256：`628F37587276D1D490A8DDBC28D0775374BD522E126289B0D93C014DF0A2C710`
- `ffmpeg.exe`：7,980,032 字节
  - SHA256：`0D30B04B008AE12BD108A32488E7E2105F50FCD27B5F80B72A8B088D9613B54A`
  - PE32+ x86-64，静态链接
- `build.log`：122,524 字节；无 error/failed；configuration 无 `--enable-libfdk-aac`
- 已替换：
  - `bin/ffmpeg.exe`
  - `bin/ffmpeg-licenses/`（已删除 `FDK-AAC.txt`，`BUILD.txt` 无 FDK 行）
- 旧版备份：`backup/ffmpeg-fdk-20261130/`
- 回归结果：
  - `_probe_music_editor`：43/43
  - `_probe_convert_hidden`：9/9
  - MP3 / M4A / FLAC / OGG 转换成功；M4A 可重新解码；剪辑+音量成功
  - 编码器无 `libfdk_aac`，原生 `aac` 存在
- 备注：本次未加入 `afade`（当前 UI 不使用），保持最小构建。
