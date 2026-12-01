# -*- coding: utf-8 -*-
"""§8.207 音乐剪辑（从 `F:\\CBZPY\\music_editor_app` 搬入听雪）。

入口：本地列表右键 →「音乐剪辑」。只搬了必要文件：
  · `audio_editor`     —— ffmpeg 探测 / 剪辑 / 波形（不依赖 ffprobe）
  · `library_manager`  —— 波形缓存
  · `ui_audio_player_widget` —— 波形 + 选区 + 试听 + 导出控件
  · `ui_audio_editor_panel` —— 可嵌入的剪辑面板（剪辑窗 / 工作台共用）
  · `ui_audio_editor_dialog` —— 窗口外壳（改用听雪的 `FramelessDialog`）
ffmpeg 复用 `bin/ffmpeg.exe`（与 libmpv、node 同一个 bin 目录）。
"""
