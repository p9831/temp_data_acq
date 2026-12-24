# Windows 便携版

适用于 Windows 10/11 x64。完整解压 `TempDataAcq-windows-x64.zip` 到可写目录，双击 `TempDataAcq.exe`。保持 `_internal` 和 `ffmpeg` 文件夹与它同级。依赖一并解压，无需安装 Python、Qt、FFmpeg 或使用 `install.cmd`。默认采集目录为 `TempDataAcq.exe` 旁的 `WinterP1/`。

真实相机启动后点击「连接相机」。有线网卡通常设为 `192.168.1.100/24`，相机默认 IP 为 `192.168.1.123`，账号和密码均为 `admin`。只模拟时，在解压后的文件夹打开 PowerShell，运行 `.\TempDataAcq.exe --mock --output WinterP1_mock`。

预览下方可点「自动对焦」。等待完成后先确认预览清晰，再按快门。鞋、袜可在「本次着装」直接选择。采集地点和拍摄距离在换人时保留，重开程序沿用上次登记的设置。

按「基本资料 → 登记 → 提交问卷 → 拍齐三种姿态 → 完成」操作。无法回答时可记「缺答」。返工时用「作废本轮并重采」。详细步骤见压缩包内的「现场操作指南.md」。

## 维护者重新打包

使用 Windows x64 和 Python 3.13。创建并激活 `.venv` 后，执行 `python -m pip install -r requirements-build-windows.txt`。下载下文指定的 FFmpeg ZIP，无需解压。

```powershell
python tools/build_windows_portable.py --ffmpeg-archive .\ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-8.1.zip --output .\.tmp\windows_release
```

脚本核对指定的 FFmpeg SHA-256，再生成独立 ZIP。每个 ZIP 中的 `ffmpeg/ffmpeg.exe` 和 `_internal` 下的 Qt DLL 保持为可替换文件。项目内的纸质同意书及采集结果不属于打包输入。

## 第三方组件

- FFmpeg `n8.1.4-43-gfc652537fd-20261223` 为 LGPL 构建，以独立进程运行。原许可证随 `ffmpeg/LICENSE.txt` 提供。[具体 Windows 构建](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-12-23-12-40/ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-8.1.zip) · [构建记录及配方](https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/tag/autobuild-2026-12-23-12-40) · [FFmpeg 源版本](https://github.com/FFmpeg/FFmpeg/commit/fc652537fd)
- Qt 和 PySide6/Shiboken6 `6.12.0`。Qt 运行库动态加载，可替换为接口兼容的构建。GNU LGPL v3 和 GPL v3 文本在 `third_party_licenses/` 中。[Qt 许可证说明](https://doc.qt.io/qt-6/lgpl.html) · [Qt 源码](https://download.qt.io/official_releases/qt/6.12/6.12.0/single/) · [PySide 源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.0)
- Python、NumPy 和 PyInstaller 的许可证均随包附带。已验证的版本为 CPython `3.13.7`、NumPy `2.5.4` 和 PyInstaller `6.18.0`。随附的 Microsoft C/C++ 运行库 DLL 来自 CPython、Qt 和 NumPy 的 Windows 分发包。
