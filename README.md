# temp_data_acq

AT600P 冬季现场快采程序。协议 `winter_p1_v2`。提供模拟相机、原生温度 TIFF 和 AD、正面及左右转快门、TSV/TCV/TPV 问卷以及到访总表。

## 下载和安装

下载 [ZIP](https://github.com/p9831/temp_data_acq/archive/refs/heads/main.zip) 并解压，或用 `git clone https://github.com/p9831/temp_data_acq.git`。随后在解压或克隆后的目录内操作。

**Windows 10/11 x64**

先装 [64 位 Python](https://www.python.org/downloads/windows/)（推荐 3.13，保留 Python Launcher）。双击 **`install.cmd`**，脚本会建立 `.venv`、安装固定版本的 Python 依赖，并在找不到 FFmpeg 时用 WinGet 安装 `Gyan.FFmpeg`。安装成功后重新打开终端。已有 FFmpeg 或只想跑模拟相机时，也可在 PowerShell 运行下面的命令。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
.\.venv\Scripts\python.exe -m acq --mock --output .\WinterP1_mock
```

**Linux Mint 21/22 x86-64**

```bash
bash install.sh
.venv/bin/python -m acq --mock --output ./WinterP1_mock
```

安装脚本通过 APT 安装 Python 虚拟环境、FFmpeg、Qt 的 X11 运行库和中文字体，随后在 `.venv` 中安装 Python 依赖。系统依赖已就绪时用 `bash install.sh --skip-apt`。有多个解释器时可用 `ACQ_INSTALL_PYTHON=/path/to/python3 bash install.sh --skip-apt`。APT 和 WinGet 安装系统依赖时可能需要权限。

### 依赖版本

| 组件 | 版本 |
| --- | --- |
| CPython | 64 位 3.10–3.14。Windows 模拟验证使用 3.13.7。 |
| NumPy | Python 3.10–3.11 使用 `2.2.6`，Python 3.12–3.14 使用 `2.5.4`。 [2.2.6](https://pypi.org/project/numpy/2.2.6/) · [2.5.4](https://pypi.org/project/numpy/2.5.4/) |
| PySide6 Essentials、shiboken6 | 均为 `6.12.0`。Linux x86-64 wheel 要求 glibc ≥ 2.34。 [PySide6 Essentials](https://pypi.org/project/PySide6-Essentials/6.12.0/) · [shiboken6](https://pypi.org/project/shiboken6/6.12.0/) |
| FFmpeg | 真实相机的 H.265 预览解码依赖 `hevc` 解码器，版本由系统包管理器提供。用 `ffmpeg -version` 和 `ffmpeg -decoders` 检查。模拟相机无需 FFmpeg。 |

Python 包以 [requirements.txt](requirements.txt) 为准。AT600P 的 Python 相机库随源码提供。

## 操作

先点「连接相机」，填写环境和衣物并确认模拟同意说明。登记本位后，用 **1、2、3** 或三个快门按钮拍正面、受试者左转、受试者右转。点「提交本轮」记录问卷时刻，点「完成并下一位」更新 `samples.csv`。模拟输出目录可自行选择。

真实采集前，将现场获批的 `approved_consent.json` 和输出目录保存在本地，设置 `ACQ_CAMERA_PASSWORD`。示例中的 IP 要替换为现场相机地址。

```powershell
.\.venv\Scripts\python.exe -m acq --host 192.168.1.123 --user admin --p1-consent .\approved_consent.json --output .\WinterP1
```

Linux 使用 `.venv/bin/python` 执行同一命令，文件路径改用 `/`。需要指定 FFmpeg 路径时，加 `--ffmpeg` 参数。

[中文操作说明、真实相机配置与 CSV 字段](docs/operation.md)
