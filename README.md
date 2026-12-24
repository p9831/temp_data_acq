# temp_data_acq

AT600P 冬季现场快采程序。Windows 便携版解压后双击 **`TempDataAcq.exe`**，打开采集界面并点击「连接相机」。源码安装版用 `python -m acq` 启动。

## 1. 准备程序

**Windows 10/11 x64 便携版**

将 `TempDataAcq-windows-x64.zip` 完整解压到可写目录，双击其中的 `TempDataAcq.exe`。Python、Qt 和 FFmpeg 随包提供，无需运行安装脚本。请保留旁边的 `_internal` 和 `ffmpeg` 文件夹。查看[便携版和打包说明](docs/windows_portable.md)。

**源码安装版**

下载 [源码 ZIP](https://github.com/p9831/temp_data_acq/archive/refs/heads/main.zip) 并解压。在包含 `install.cmd` 和 `acq/` 的目录运行命令。

- 在 **Windows 10/11 x64** 上，安装 [64 位 Python](https://www.python.org/downloads/windows/)（推荐 3.13），双击 `install.cmd`。脚本会创建 `.venv` 并安装依赖，缺少 FFmpeg 时通过 WinGet 安装。完成后打开新的终端，让 FFmpeg 的 PATH 更新生效。
- 在 **Linux Mint 21/22 x86-64** 上，运行 `bash install.sh`。脚本会安装系统组件和 Python 依赖，并创建 `.venv`。

## 2. 配置有线网卡

给相机上电，用网线连接电脑，在**有线网卡**的 IPv4 设置中填写以下信息。

| 项目 | 设置 |
| --- | --- |
| 电脑有线网卡 IP | `192.168.1.100` |
| 子网掩码 | `255.255.255.0`（前缀长度 `24`） |
| 网关、DNS | 网线直连时留空 |
| 相机默认 IP | `192.168.1.123` |
| 相机默认用户名和密码 | 均为 `admin` |

可用 `ping 192.168.1.123` 检查连通性。程序默认使用该 IP，启动无需提供浏览器网址。

## 3. 启动真机采集

Windows 便携版双击 `TempDataAcq.exe`。源码版使用以下方式启动。

Windows 命令提示符（CMD）

```bat
.venv\Scripts\activate.bat
python -m acq
```

Linux Mint

```bash
source .venv/bin/activate
python -m acq
```

PowerShell 也可直接运行 `.\.venv\Scripts\python.exe -m acq`。打开界面后点击「连接相机」。默认数据目录为 `WinterP1/`。

相机改过地址或用户名时，追加 `--host` 或 `--user`。相机改过密码时，在启动前设置环境变量 `ACQ_CAMERA_PASSWORD`。可用 `--output` 更改数据目录，或用 `--ffmpeg` 指定 FFmpeg 路径。

## 4. 登记与采集

纸质知情同意书由课题组在现场说明并签署。程序无需准备或载入同意文件。连接相机后，填写采集地点、操作员和匿名编号，勾选纸质协议已签署，点击「登记并开始本位」。

预览左下角的「自动对焦」可在登记前或拍照间隙使用。等对焦完成并确认画面清晰后再拍。「本次着装」可直接选择鞋、袜。采集地点和距离会在换人时保留，重开程序会带回上次登记的布置。

先填基本资料再登记，提交问卷后才能拍照。正面、左转、右转各至少成功一张，才可「完成并下一位」。资料或问卷可明确记为「缺答」。需返工时用「作废本轮并重采」。[现场操作指南](docs/p1_quick_guide.md)

共享范围仍在界面单独记录，默认「未询问或未决定」。`samples.csv` 的 `sharing_scope` 列可用于筛选共享数据。

## 模拟自检

先激活 `.venv`，再运行 `python -m acq --mock --output WinterP1_mock`。

## 依赖版本

| 组件 | 版本 |
| --- | --- |
| CPython | 64 位 3.10–3.14。Windows 模拟验证使用 3.13.7。 |
| NumPy | Python 3.10–3.11 使用 `2.2.6`，Python 3.12–3.14 使用 `2.5.4`。 [2.2.6](https://pypi.org/project/numpy/2.2.6/) · [2.5.4](https://pypi.org/project/numpy/2.5.4/) |
| PySide6 Essentials、shiboken6 | 均为 `6.12.0`。Linux x86-64 wheel 要求 glibc ≥ 2.34。 [PySide6 Essentials](https://pypi.org/project/PySide6-Essentials/6.12.0/) · [shiboken6](https://pypi.org/project/shiboken6/6.12.0/) |
| FFmpeg | 真实相机的 H.265 预览解码依赖 `hevc` 解码器，版本由系统包管理器提供。用 `ffmpeg -version` 和 `ffmpeg -decoders` 检查。模拟相机无需 FFmpeg。 |

Python 包以 [requirements.txt](requirements.txt) 为准。AT600P 的 Python 相机库随源码提供。Linux Mint 系统依赖已齐备时，可用 `bash install.sh --skip-apt`。

[中文操作说明与 CSV 字段](docs/operation.md)
