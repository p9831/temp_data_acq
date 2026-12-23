"""AT600P 相机 HTTP 控制 API（/v1 REST，Web UI 同款接口）。

参考 docs/camera_api.md，登录后所有请求带 X-Token。
"""

from __future__ import annotations

import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .live import HEIGHT, WIDTH

DEFAULT_TIMEOUT = 8.0
_MEASUREMENT_GRID = 8192
#: 相机 token 实测约 60 秒过期；提前刷新，避免长对焦扫描中途 401。
TOKEN_REFRESH_AFTER_S = 45.0

# 伪彩索引（TAS/相机 UI 里的顺序，实际可用值以设备为准）
PALETTES = {0: "白热", 1: "黑热", 2: "彩虹", 3: "彩虹HC", 4: "铁红"}


class CameraError(RuntimeError):
    pass


class CameraAPI:
    """相机 REST API 客户端。"""

    def __init__(self, host: str = "192.168.1.123", port: int = 80, timeout: float = DEFAULT_TIMEOUT):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.base = f"http://{host}:{port}/v1"
        self.token: str | None = None
        self._user: str | None = None
        self._password: str | None = None
        self._token_at = 0.0
        self._auth_lock = threading.RLock()

    # ---------------------------------------------------------------- 基础
    def _relogin(self) -> None:
        if not self._user:
            raise CameraError("相机 token 已失效，且没有保存登录凭据，无法自动重登")
        with self._auth_lock:
            self.token = None
            data = self._request(
                "GET", "/user/login",
                {"username": self._user, "password": self._password or ""},
                _retry_auth=False,
            )
            self.token = data["Token"]
            self._token_at = time.monotonic()

    def _request(self, method: str, path: str, params: dict | None = None, body=None,
                 _retry_auth: bool = True):
        # 主动刷新：相机 token 实测约 60s 过期；长对焦/配置操作时提前重登。
        if (_retry_auth and self.token and self._user
                and time.monotonic() - self._token_at > TOKEN_REFRESH_AFTER_S):
            try:
                self._relogin()
            except CameraError:
                pass
        url = self.base + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = None
        headers = {}
        if self.token:
            headers["X-Token"] = self.token
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json;charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
            raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and _retry_auth and self._user:
                with self._auth_lock:
                    self._relogin()
                return self._request(method, path, params, body, _retry_auth=False)
            raise CameraError(f"{method} {path} 失败: HTTP {exc.code}") from exc
        except Exception as exc:  # noqa: BLE001
            raise CameraError(f"{method} {path} 失败: {exc}") from exc
        try:
            payload = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            raise CameraError(f"{method} {path} 返回非 JSON: {exc}") from exc
        if payload.get("Code") != 200:
            if int(payload.get("Code") or 0) == 401 and _retry_auth and self._user:
                with self._auth_lock:
                    self._relogin()
                return self._request(method, path, params, body, _retry_auth=False)
            raise CameraError(f"{method} {path} 返回 {payload.get('Code')}: {payload.get('Message')}")
        return payload.get("Data")

    def get(self, path: str, params: dict | None = None):
        return self._request("GET", path, params)

    def put(self, path: str, params: dict | None = None, body=None):
        return self._request("PUT", path, params, body)

    def post(self, path: str, body, params: dict | None = None):
        return self._request("POST", path, params, body)

    # ---------------------------------------------------------------- 登录
    def login(self, username: str = "admin", password: str = "admin") -> str:
        self._user = str(username)
        self._password = str(password)
        data = self._request(
            "GET", "/user/login",
            {"username": self._user, "password": self._password},
            _retry_auth=False,
        )
        self.token = data["Token"]
        self._token_at = time.monotonic()
        return self.token

    def logout(self) -> None:
        try:
            self._request("GET", "/user/logout", _retry_auth=False)
        except CameraError:
            pass
        self.token = None

    # ---------------------------------------------------------------- 设备信息
    def device_info(self) -> dict:
        return {
            "sn": (self.get("/cmd01/statusmenu/GetSN") or "").rstrip("\x00"),
            "pn": (self.get("/cmd01/statusmenu/GetPN") or "").rstrip("\x00"),
            "width": self.get("/cmd01/statusmenu/GetFocalPlaneWidth"),
            "height": self.get("/cmd01/statusmenu/GetFocalPlaneHeight"),
            "fpa_temp": self.get("/cmd01/statusmenu/GetFocalPlaneTemperature"),
            "core_temp": self.get("/cmd01/setupmenu/GetCoreTemperature"),
        }

    # ---------------------------------------------------------------- 伪彩 / 显示
    def get_palette(self) -> int:
        return self.get("/cmd01/video/GetPallet")

    def set_palette(self, index: int) -> None:
        # 相机参数名是 color（0 基，4=铁红）
        self.put("/cmd01/video/SetPallet", {"color": int(index)})

    def get_stretch(self) -> tuple[int, int, bool]:
        low = self.get("/cmd07/temperaturealarm/GetStretchLowValue")
        high = self.get("/cmd07/temperaturealarm/GetStretchHighValue")
        on = self.get("/cmd07/temperaturealarm/GetStretchSwitch")
        return low, high, on

    def set_stretch(self, low_c: float, high_c: float, manual: bool = True) -> tuple[int, int, bool]:
        """设置显示温宽（单位 °C，内部 1e-4 °C）。manual=True 用手动范围。"""
        self.put("/cmd07/temperaturealarm/SetStretchLowValue", {"lowValue": int(round(low_c * 10000))})
        self.put("/cmd07/temperaturealarm/SetStretchHighValue", {"highValue": int(round(high_c * 10000))})
        self.put("/cmd07/temperaturealarm/SetStretchSwitch", {"enable": bool(manual)})
        return self.get_stretch()

    def get_agc(self) -> dict:
        return {
            "mode": self.get("/cmd01/agcmenu/GetAGCMode"),
            "brightness": self.get("/cmd01/agcmenu/GetBrightness"),
            "contrast": self.get("/cmd01/agcmenu/GetContrast"),
            "dde": self.get("/cmd01/agcmenu/GetDDE"),
            "dde_gears": self.get("/cmd01/agcmenu/GetDDEGears"),
            "filter": self.get("/cmd01/agcmenu/GetImageFilter"),
            "rollover": self.get("/cmd01/agcmenu/GetImageRolloverType"),
        }

    def set_agc(self, mode: int, brightness: int | None = None, contrast: int | None = None) -> dict:
        """mode: 0=手动（亮度/对比度可调）, 1=自动0, 2=自动1。"""
        if mode not in (0, 1, 2):
            raise ValueError("mode 只能是 0/1/2")
        if brightness is not None and not (0 <= int(brightness) <= 255):
            raise ValueError("brightness 超出 0~255")
        if contrast is not None and not (0 <= int(contrast) <= 255):
            raise ValueError("contrast 超出 0~255")
        self.put("/cmd01/agcmenu/SetAGCMode", {"mode": int(mode)})
        if brightness is not None:
            self.put("/cmd01/agcmenu/SetBrightness", {"bright": int(brightness)})
        if contrast is not None:
            self.put("/cmd01/agcmenu/SetContrast", {"contrast": int(contrast)})
        return self.get_agc()

    def set_dde(self, enable: bool, gears: int | None = None) -> None:
        self.put("/cmd01/agcmenu/SetDDE", {"enable": bool(enable)})
        if gears is not None:
            self.put("/cmd01/agcmenu/SetDDEGears", {"gear": int(gears)})

    def set_image_filter(self, enable: bool) -> None:
        self.put("/cmd01/agcmenu/SetImageFilter", {"enable": bool(enable)})

    def get_temp_osd(self) -> dict:
        return self.get("/video/videoEnc/GetTempDataShowEnable")

    def set_temp_osd(self, enabled: bool) -> dict:
        q = {k: str(bool(enabled)).lower() for k in
             ("FrameEnable", "HighEnable", "LowEnable", "AvgEnable", "CenEnable")}
        self.put("/video/videoEnc/SetTempDataShowEnable", q)
        return self.get_temp_osd()

    def set_pre_overlay(self, enable: bool) -> None:
        self.put("/video/videoEnc/SetTempDataPreOverlay", {"enable": bool(enable)})

    def get_titles(self) -> list:
        return self.get("/video/videoEnc/GetTitles") or []

    def clear_titles(self) -> None:
        for t in self.get_titles():
            self.put("/video/videoEnc/DelTitle", {"index": t.get("Index", 0)})

    def get_temp_data_param(self) -> dict:
        return self.get("/video/videoEnc/GetTempDataParam")

    def set_temp_data_param(self, enable: bool, fps: int = 25) -> None:
        self.put("/video/videoEnc/SetTempDataParam", {"enable": str(bool(enable)).lower(), "fps": int(fps)})

    # ---------------------------------------------------------------- 测温参数
    def get_temperature_range(self) -> int:
        return self.get("/cmd07/commoncommand/GetTemperatureRange")

    def choose_temperature_range(self, value: int) -> None:
        self.put("/cmd07/commoncommand/TemperatureRangeChoose", {"temprange": int(value)})

    def get_emissivity(self) -> int:
        return self.get("/cmd07/commoncommand/GetEmissivity")

    def set_emissivity(self, value: float) -> None:
        if not (0.01 <= float(value) <= 1.0):
            raise ValueError(f"emissivity 超出 0.01~1.0: {value}")
        self.put("/cmd07/commoncommand/SetEmissivity", {"emissivity": int(round(float(value) * 10000))})

    def get_distance(self) -> int:
        return self.get("/cmd07/commoncommand/GetDistance")

    def set_distance(self, meters: float) -> None:
        if float(meters) < 0.01:
            raise ValueError(f"distance 必须 >= 0.01m: {meters}")
        self.put("/cmd07/commoncommand/SetDistance", {"distance": int(round(float(meters) * 10000))})

    def get_atmospheric_temperature(self) -> int:
        return self.get("/cmd07/commoncommand/GetAtmosphericTemperature")

    def set_atmospheric_temperature(self, celsius: float) -> None:
        self.put("/cmd07/commoncommand/SetAtmosphericTemperature", {"atmostmp": int(round(celsius * 10000))})

    def get_reflected_temperature(self) -> int:
        return self.get("/cmd07/commoncommand/GetReflectedTemperature")

    def set_reflected_temperature(self, celsius: float) -> None:
        self.put("/cmd07/commoncommand/SetReflectedTemperature", {"reflettmp": int(round(celsius * 10000))})

    def get_transmittance(self) -> int:
        return self.get("/cmd07/commoncommand/GetAtmosphericTransmissivity")

    def set_transmittance(self, value: float) -> None:
        if not (0.01 <= float(value) <= 1.0):
            raise ValueError(f"transmittance 超出 0.01~1.0: {value}")
        self.put("/cmd07/commoncommand/SetAtmosphericTransmissivity",
                 {"atmosTrans": int(round(float(value) * 10000))})

    # 兼容命名
    get_transmissivity = get_transmittance

    # ---------------------------------------------------------------- 温度读数
    def whole_frame_stats(self) -> dict:
        """整帧 Min/Avg/Max/Center（0.1K）与极值点（0–8191 归一化坐标）。"""
        data = self.post(
            "/cmd07/allTempGet/GetTpcTemperatureArray",
            [{"Start": {"X": 0, "Y": 0}, "End": {"X": 0, "Y": 0}, "Mode": 3}],
        )
        return data[0] if data else {}

    def region_temps(self, rects: list[tuple[int, int, int, int]], chunk: int = 10) -> list[dict]:
        """矩形区域温度统计。rects: (x1,y1,x2,y2) 像素坐标（含端点）。

        相机把横纵轴分别归一化到 0–8191，不能在 640×512 上统一乘 16。
        """
        def edge(pixel: int, size: int) -> int:
            return (pixel * _MEASUREMENT_GRID + size - 1) // size

        out: list[dict] = []
        for i in range(0, len(rects), chunk):
            body = [
                {
                    "Start": {"X": edge(x1, WIDTH), "Y": edge(y1, HEIGHT)},
                    "End": {"X": edge(x2 + 1, WIDTH) - 1,
                            "Y": edge(y2 + 1, HEIGHT) - 1},
                    "Mode": 1,
                }
                for x1, y1, x2, y2 in rects[i:i + chunk]
            ]
            data = self.post("/cmd07/allTempGet/GetTpcTemperatureArray", body)
            out.extend(data or [])
        return out

    def point_temps(self, points: list[tuple[int, int]], chunk: int = 10) -> list[dict]:
        """查询像素中心对应的相机点温度。"""
        out: list[dict] = []
        for i in range(0, len(points), chunk):
            body = []
            for x, y in points[i:i + chunk]:
                point = {"X": (2 * x + 1) * _MEASUREMENT_GRID // (2 * WIDTH),
                         "Y": (2 * y + 1) * _MEASUREMENT_GRID // (2 * HEIGHT)}
                body.append({"Start": point, "End": point, "Mode": 0})
            data = self.post("/cmd07/allTempGet/GetTpcTemperatureArray", body)
            out.extend(data or [])
        return out

    @staticmethod
    def raw_to_celsius(raw: int) -> float:
        return raw / 10.0 - 273.15

    # ---------------------------------------------------------------- 聚焦电机
    def get_focus_position(self) -> int:
        position = self.get("/cmd08/focusmotororder/GetFocusMotorLocation")
        if type(position) is not int or position < 0:
            raise CameraError(f"相机返回无效的聚焦位置: {position!r}")
        return position

    def get_focus(self) -> dict:
        return {
            "position": self.get_focus_position(),
            "journey": self.get("/cmd08/focusmotororder/GetFocusMotorJourney"),
        }

    def drive_focus(self, shottype: int = 1, adjusttype: int = 0) -> None:
        """驱动聚焦电机。shottype: 1/2（两个方向）；adjusttype: 0=连续，1=单步。"""
        self.put("/cmd08/focusmotororder/DriveFocusMotorRotate",
                 {"shottype": int(shottype), "adjusttype": int(adjusttype)})

    def stop_focus(self) -> None:
        self.put("/cmd08/focusmotororder/StopFocusMotorRotate")

    def focus_preset(self, num: int, preset_type: int = 0, focus_type: int = 0) -> None:
        """转动到预置位（相机预置 1..N，不是绝对位置）。"""
        self.put("/cmd08/focusmotororder/RotateFocusMotorToPreset",
                 {"num": int(num), "type": int(preset_type), "focusType": int(focus_type)})

    # ---------------------------------------------------------------- 自动聚焦
    def trigger_tas_auto_focus(self) -> None:
        """发送桌面 TAS 的一次对焦指令；桥接应答只确认接收报文。"""
        # UART 内帧：AA、长度 05、组 08、指令 2F、写 01、参数 00、
        # 累加校验 E7、帧尾 EB AA。HyvStream 的 TCP 写封装为 7D FF 00 00。
        packet = bytes.fromhex("7d ff 00 00 aa 05 08 2f 01 00 e7 eb aa")
        ack = bytearray()
        try:
            with socket.create_connection((self.host, 36399), timeout=self.timeout) as conn:
                conn.sendall(packet)
                while len(ack) < 4:
                    chunk = conn.recv(4 - len(ack))
                    if not chunk:
                        break
                    ack.extend(chunk)
        except OSError as exc:
            raise CameraError(f"TAS 单次对焦通信失败: {exc}") from exc
        if ack != bytes.fromhex("7d ff 00 7b"):
            raise CameraError(f"TAS 单次对焦桥接应答异常: {ack.hex(' ') or '空应答'}")

    def get_lens_type(self) -> int:
        """镜头类型（相机接口 0 基；1=定焦，2=连续变焦，3=定焦可调，4=双视场）。"""
        return int(self.get("/cmd08/generalorder/GetLensType"))

    def get_auto_focus(self) -> bool | None:
        """读取自动聚焦使能状态；设备不支持时抛 CameraError。"""
        value = self.get("/cmd08/generalorder/GetAutoFocus")
        if value is None:
            return None
        return bool(value)

    def set_auto_focus(self, enable: bool) -> None:
        """设置连续自动聚焦使能（一般采集时不需要开启）。"""
        self.put("/cmd08/generalorder/SetAutoFocus",
                 {"enable": 1 if enable else 0})

    def auto_focus(self, lenstype: int | None = None) -> None:
        """触发网页端的自动聚焦接口，用于支持该接口的固件。

        Web UI：``PUT /v1/cmd08/generalorder/AutoFocus``，参数 ``lenstype``。
        无法确定镜头类型时使用 ``primeisadjustable``（定焦可调）对应的 2。
        该命令通常立即返回，电机在后台完成对焦；调用方需要等待位置稳定后
        再调用 ``stop_focus()``。
        """
        if lenstype is None:
            try:
                lens = self.get_lens_type()
                # Web UI 的 roundtype=GetLensType+1，AutoFocus 传 roundtype-1，
                # 即 GetLensType 原值；仅对 0..3 的合理值直接使用。
                lenstype = lens if 0 <= int(lens) <= 3 else 2
            except Exception:  # noqa: BLE001
                lenstype = 2
        payload = {"lenstype": int(lenstype)}
        # Web 端把参数放在 query string；部分固件也接受 JSON body。
        try:
            self.put("/cmd08/generalorder/AutoFocus", params=payload)
        except CameraError:
            self.put("/cmd08/generalorder/AutoFocus", body=payload)
