# temp_data_acq

AT600P 冬季现场快采程序。安装完成后，在项目目录运行 **`python -m acq`** 打开采集界面，点击「连接相机」。

## 1. 安装

下载 [ZIP](https://github.com/p9831/temp_data_acq/archive/refs/heads/main.zip) 并解压。后续命令均在包含 `install.cmd` 和 `acq/` 的目录运行。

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

## 4. 正式登记前准备研究参与说明

`approved_consent.json` 保存采集现场向受试者出示的说明。受试者了解本研究及采集内容后，自行决定是否参加。操作员在界面逐人记录参与同意和数据共享范围，两项分开填写。安装、启动、连接相机、看预览和模拟自检都可以直接使用。当前版本在载入说明后才开放正式登记。

1. 打开仓库根目录的 [approved_consent.example.json](approved_consent.example.json)。示例中的 `version` 留空，`text` 是占位提示。
2. 文案确认后，将 `version` 填为该说明的实际版本号，例如 `v1.0`。将 `text` 替换为向受试者出示的已确认说明全文。
3. 将填写好的文件以 UTF-8 JSON 另存为 `approved_consent.json`，和 `install.cmd`、`acq/` 放在同一层。每个正式采集点可使用研究团队确认的同一版本。这份正式文案保存在采集电脑上。
4. 在项目目录运行 `python -m acq`。程序在启动时自动读取，操作员可在「本位登记与授权」中点「查看同意说明」。每次登记会在 `visit.json` 留存该次使用的说明版本和正文。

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
