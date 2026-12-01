@echo off
rem GBK-encoded file; pin the code page FIRST so Chinese shows right under cmd and PowerShell
chcp 936 >nul
rem ============================================================
rem  MusicPlayer 独立音频播放器 - 启动入口
rem  双击即可运行；自动定位 Python，默认用 pythonw 启动（不带黑色控制台窗口）。
rem  需要看报错/日志时：在命令行执行  start.bat console
rem  日志文件：本目录下 MusicPlayer_Log.txt
rem ============================================================
setlocal
cd /d "%~dp0"

rem ---- 1. 从候选路径定位 Python（优先用户的 3.13，其次 3.12/3.11）----
set "PYW="
if exist "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not defined PYW (
    where pythonw >nul 2>&1 && set "PYW=pythonw"
)
if not defined PYW (
    echo [错误] 未找到 Python 解释器。
    echo        请安装 Python 3.11+ 并勾选 Add to PATH，然后重试。
    pause
    exit /b 1
)

rem ---- 2. 由 pythonw 推出同目录的 python.exe（做依赖自检用）----
set "PYC=%PYW:pythonw.exe=python.exe%"
if /i "%PYW%"=="pythonw" set "PYC=python"

rem ---- 3. 依赖自检：缺 PySide6 时明确报错，而不是双击后无声无息 ----
"%PYC%" -c "import PySide6.QtMultimedia" 1>nul 2>&1
if errorlevel 1 (
    echo.
    echo [错误] 当前 Python 缺少 PySide6，无法启动 MusicPlayer。
    echo        Python 路径: %PYC%
    echo        修复命令   : "%PYC%" -m pip install PySide6
    echo.
    pause
    exit /b 1
)

rem ---- 4. 启动 ----
if /i "%~1"=="console" goto :console

start "" "%PYW%" "%~dp0main.py"
exit /b 0

:console
echo ============================================================
echo  MusicPlayer 正在启动（控制台模式，便于排查）
echo  Python  : %PYC%
echo  运行目录: %CD%
echo  日志    : %CD%\MusicPlayer_Log.txt
echo ============================================================
echo.
"%PYC%" "%~dp0main.py"
set "EXIT=%ERRORLEVEL%"
echo.
echo ============================================================
echo  MusicPlayer 已退出，退出码=%EXIT%
echo ============================================================
if not "%EXIT%"=="0" (
    echo.
    echo  [提示] 异常退出，请查看 MusicPlayer_Log.txt
    pause
)
exit /b %EXIT%
