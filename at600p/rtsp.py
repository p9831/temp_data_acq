"""纯 Python RTSP 客户端：持续收流，读取 AT600P 的逐像素测温数据轨。

相机的数据轨（trackID=4, RTP PT=107）每帧 655360 字节 = 640×512×2，
以两个 8bit 平面发送：高字节平面 + 低字节平面，合成 16bit AD 值。

可靠性设计：
- 后台接收线程 + 有界帧缓冲，读取默认取最新帧；
- 每帧带 RTP 时间戳、接收单调时钟、帧序号；
- 接收线程拥有**自己的 socket、缓冲和会话号**，关闭/重开时旧线程不会污染新会话；
- RTSP 响应解析是“完整后才消费”的增量状态机，body 超时不会丢失解析状态；
- 保活检查在每个循环迭代执行，OPTIONS 遇到 401 会用 Digest 鉴权重试，失败会标记连接不健康。
"""

from __future__ import annotations

import hashlib
import re
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass

DEFAULT_URL = "rtsp://192.168.1.123:554/cam/realmonitor?channel=1&subtype=0"
FRAME_SIZE = 640 * 512 * 2
DATA_RTP_PT = 107


class RTSPError(RuntimeError):
    pass


@dataclass(frozen=True)
class FrameRecord:
    """一帧完整测温数据及其时间信息。"""

    data: bytes
    rtp_ts: int          # RTP 源时间戳（数据轨 90kHz 时钟）
    recv_ts: float       # time.monotonic() 接收时刻
    seq: int             # 本连接内递增帧序号

    def __len__(self) -> int:
        return len(self.data)


class RTSPClient:
    """RTSP 客户端（TCP interleaved RTP），后台持续收流。"""

    def __init__(self, url: str = DEFAULT_URL, timeout: float = 10.0,
                 buffer_frames: int = 8, keepalive: float = 20.0):
        self.url = url
        self.timeout = timeout
        self.buffer_frames = buffer_frames
        self.keepalive = keepalive
        self.sock: socket.socket | None = None
        self.session: str | None = None
        self.channels: dict[str, tuple[int, int]] = {}
        self.data_channel: int | None = None
        self.video_channel: int | None = None
        self.video_handler = None  # callable(payload_without_rtp_header)

        self._user = "admin"
        self._password = "admin"
        m = re.match(r"rtsp://(?:([^:@/]+):([^@/]+)@)?([^/:]+)(?::(\d+))?(/.*)?$", url)
        if m:
            self._user = m.group(1) or "admin"
            self._password = m.group(2) or "admin"
            self._host = m.group(3)
            self._port = int(m.group(4) or 554)
        else:
            raise RTSPError(f"无法解析 RTSP 地址: {url}")

        self._cond = threading.Condition()
        self._frames: deque[FrameRecord] = deque(maxlen=buffer_frames)
        self._buf = bytearray()          # 握手阶段使用
        self._groups: dict[int, bytearray] = {}
        self._order: list[int] = []
        self._opened = False
        self._rx_error: str | None = None
        self._rx_thread: threading.Thread | None = None
        self._rx_stop: threading.Event | None = None   # 每个会话独立
        self._session_id = 0
        self._frame_seq = 0
        self._frames_received = 0
        self._frames_dropped = 0
        self._last_rtp_ts = 0

    # ------------------------------------------------------------ 状态
    @property
    def opened(self) -> bool:
        return self._opened

    @property
    def error(self) -> str | None:
        return self._rx_error

    def stats(self) -> dict:
        with self._cond:
            return {
                "opened": self._opened,
                "error": self._rx_error,
                "buffered": len(self._frames),
                "received": self._frames_received,
                "dropped": self._frames_dropped,
                "last_rtp_ts": self._last_rtp_ts,
                "session_id": self._session_id,
            }

    def _reset_comms(self) -> None:
        self._buf.clear()
        self._groups.clear()
        self._order.clear()
        self.channels = {}
        self.data_channel = None
        self.video_channel = None
        self.session = None
        with self._cond:
            self._frames.clear()
            self._rx_error = None
            self._cond.notify_all()

    # ------------------------------------------------------------ 底层收发
    def _send_raw(self, sock: socket.socket | None, method: str, url: str,
                  headers: dict, seq: str | None = None) -> None:
        if sock is None:
            raise RTSPError("socket 未建立")
        headers = dict(headers)
        headers.setdefault("CSeq", seq or str(int(time.time() * 1000) % 1000000))
        headers.setdefault("User-Agent", "at600p-sdk")
        if self.session:
            headers.setdefault("Session", self.session)
        msg = f"{method} {url} RTSP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
        sock.sendall(msg.encode())

    @staticmethod
    def _recv_into(sock: socket.socket, buf: bytearray, timeout: float = 0.5) -> None:
        sock.settimeout(timeout)
        chunk = sock.recv(65536)
        if not chunk:
            raise RTSPError("RTSP 连接被相机关闭")
        buf += chunk

    # ------------------------------------------------------------ 解析（状态可恢复）
    @staticmethod
    def _try_parse_response(buf: bytearray):
        """完整响应可解析时消费并返回 (status, headers, body)；否则 None。

        只有缓冲区确实以 ``RTSP/`` 开头时才按响应解析：交织（interleaved）
        RTP 负载是二进制，里面可能正好出现 ``\r\n\r\n``，之前会被误判成
        “RTSP 响应异常”并让接收线程退出（保活/长录像随机断流的根因）。
        """
        if not buf.startswith(b"RTSP/"):
            return None
        idx = buf.find(b"\r\n\r\n")
        if idx < 0:
            return None
        head = bytes(buf[:idx]).decode("utf-8", "replace")
        lines = head.split("\r\n")
        m = re.match(r"RTSP/\d\.\d (\d+)", lines[0]) if lines else None
        if not m:
            raise RTSPError(f"RTSP 响应异常: {lines[0]!r}")
        headers: dict[str, list[str]] = {}
        for line in lines[1:]:
            k, _, v = line.partition(":")
            if k:
                headers.setdefault(k.strip().lower(), []).append(v.strip())
        length = int(headers.get("content-length", ["0"])[0] or 0)
        need = idx + 4 + length
        if len(buf) < need:
            return None  # body 未到齐：保留头部，等待后续数据
        body = bytes(buf[idx + 4:need])
        del buf[:need]
        return int(m.group(1)), headers, body

    def _try_consume_interleaved(self, buf: bytearray, session_id: int) -> bool:
        if len(buf) < 4 or buf[0] != 0x24:
            return False
        length = int.from_bytes(buf[2:4], "big")
        if len(buf) < 4 + length:
            return False
        channel = buf[1]
        payload = bytes(buf[4:4 + length])
        del buf[:4 + length]
        self._handle_rtp(channel, payload, session_id)
        return True

    def _handle_rtp(self, channel: int, payload: bytes, session_id: int) -> None:
        if len(payload) < 12:
            return
        if session_id != self._session_id:
            return
        if channel == self.video_channel:
            if self.video_handler is not None and len(payload) > 12:
                self.video_handler(payload[12:])
            return
        if channel != self.data_channel:
            return
        if (payload[1] & 0x7F) != DATA_RTP_PT:
            return
        rtp_ts = int.from_bytes(payload[4:8], "big")
        if rtp_ts not in self._groups:
            self._groups[rtp_ts] = bytearray()
            self._order.append(rtp_ts)
            if len(self._order) > 64:
                old = self._order.pop(0)
                self._groups.pop(old, None)
        self._groups[rtp_ts] += payload[12:]
        frame = self._groups.get(rtp_ts)
        if frame is not None and len(frame) >= FRAME_SIZE:
            del self._groups[rtp_ts]
            self._order.remove(rtp_ts)
            rec = FrameRecord(bytes(frame[:FRAME_SIZE]), rtp_ts, time.monotonic(), 0)
            with self._cond:
                if session_id != self._session_id:
                    return
                self._frame_seq += 1
                self._frames_received += 1
                self._last_rtp_ts = rtp_ts
                rec = FrameRecord(rec.data, rtp_ts, rec.recv_ts, self._frame_seq)
                self._frames.append(rec)
                self._cond.notify_all()

    # ------------------------------------------------------------ 握手
    def _wait_response(self, buf: bytearray, sock: socket.socket,
                       deadline: float, session_id: int):
        while True:
            # 先消费交织 RTP：保活期间缓冲区里主要是二进制视频/测温包，
            # 必须先剔除它们，再判断是否出现了 RTSP 响应。
            if self._try_consume_interleaved(buf, session_id):
                continue
            msg = self._try_parse_response(buf)
            if msg is not None:
                return msg
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RTSPError("RTSP 响应超时")
            self._recv_into(sock, buf, min(remaining, self.timeout))

    def request(self, method: str, url: str, headers: dict | None = None,
                _retry: bool = True, timeout: float | None = None):
        """握手阶段使用：发送请求并读取完整响应（含 body）。"""
        self._send_raw(self.sock, method, url, headers or {})
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        status, resp_headers, body = self._wait_response(self._buf, self.sock, deadline, self._session_id)
        if status == 401 and _retry:
            challenge = resp_headers.get("www-authenticate", [""])[0]
            auth = self._digest_header(method, url, challenge)
            return self.request(method, url, {**(headers or {}), "Authorization": auth},
                                _retry=False, timeout=timeout)
        if status >= 400:
            raise RTSPError(f"{method} {url} -> {status}")
        return status, resp_headers, body

    def _digest_header(self, method: str, uri: str, challenge: str) -> str:
        fields = dict(re.findall(r'(\w+)="?([^",]+)"?', challenge))
        realm = fields.get("realm", "")
        nonce = fields.get("nonce", "")
        qop = fields.get("qop", "")
        ha1 = hashlib.md5(f"{self._user}:{realm}:{self._password}".encode()).hexdigest()
        ha2 = hashlib.md5(f"{method}:{uri}".encode()).hexdigest()
        if qop:
            nc = "00000001"
            cnonce = hashlib.md5(str(time.time()).encode()).hexdigest()[:16]
            resp = hashlib.md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}".encode()).hexdigest()
            return (f'Digest username="{self._user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
                    f'response="{resp}", qop={qop}, nc={nc}, cnonce="{cnonce}"')
        resp = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
        return f'Digest username="{self._user}", realm="{realm}", nonce="{nonce}", uri="{uri}", response="{resp}"'

    def open(self) -> None:
        if self._opened:
            raise RTSPError("RTSP 会话已经打开；如需重连请先 close()")
        if self._rx_thread is not None and self._rx_thread.is_alive():
            raise RTSPError("上一会话的接收线程尚未退出，拒绝重开")
        self._reset_comms()
        self._session_id += 1
        session_id = self._session_id
        self._frame_seq = 0
        sock = socket.create_connection((self._host, self._port), timeout=self.timeout)
        self.sock = sock
        try:
            status, headers, body = self.request("DESCRIBE", self.url, {"Accept": "application/sdp"})
            sdp = body.decode("utf-8", "replace")
            base = headers.get("content-base", [self.url])[0]
            controls = re.findall(r"a=control:(trackID=\d+)", sdp)
            if not controls:
                raise RTSPError("SDP 中没有找到 trackID 控制项")
            for name, tid, il in [("video", "trackID=0", "0-1"), ("data", "trackID=4", "8-9")]:
                if tid not in controls:
                    continue
                sep = "" if base.endswith("/") else "/"
                ctrl = base + sep + tid
                status, resp, _ = self.request(
                    "SETUP", ctrl, {"Transport": f"RTP/AVP/TCP;unicast;interleaved={il}"})
                m2 = re.search(r"interleaved=(\d+)-(\d+)", resp.get("transport", [""])[0])
                if m2:
                    self.channels[name] = (int(m2.group(1)), int(m2.group(2)))
                if resp.get("session"):
                    self.session = resp["session"][0].split(";")[0]
            if self.session is None:
                raise RTSPError("SETUP 未返回 Session")
            self.data_channel = self.channels.get("data", (8, 9))[0]
            self.video_channel = self.channels.get("video", (0, 1))[0]
            self.request("PLAY", self.url, {"Range": "npt=0.000-"})
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            self.sock = None
            self._reset_comms()
            raise
        self._opened = True
        self._rx_stop = threading.Event()
        initial = bytes(self._buf)
        self._buf = bytearray()
        self._rx_thread = threading.Thread(
            target=self._receiver,
            args=(sock, bytearray(initial), session_id, self._rx_stop),
            name=f"rtsp-rx-{session_id}", daemon=True,
        )
        self._rx_thread.start()

    # ------------------------------------------------------------ 接收线程（独立 socket/缓冲）
    def _receiver(self, sock: socket.socket, buf: bytearray, session_id: int,
                  stop: threading.Event) -> None:
        err: str | None = None
        last_keepalive = time.monotonic()
        try:
            while not stop.is_set():
                progressed = False
                while True:
                    if self._try_consume_interleaved(buf, session_id):
                        progressed = True
                        continue
                    msg = self._try_parse_response(buf)
                    if msg is None:
                        break
                    status, headers, _ = msg
                    progressed = True
                    if status >= 500:
                        raise RTSPError(f"RTSP 服务端错误 {status}")
                # 每次迭代都检查保活（R05）
                now = time.monotonic()
                if now - last_keepalive > self.keepalive:
                    self._rx_keepalive(sock, buf, session_id)
                    last_keepalive = time.monotonic()
                if progressed:
                    continue
                try:
                    self._recv_into(sock, buf, min(0.5, self.timeout))
                except socket.timeout:
                    # 0.5s 内没有新包是正常的（相机静帧/网络抖动），继续循环；
                    # 之前这里让接收线程整体退出，但 _opened 仍为 True，造成永久静默停收。
                    continue
        except Exception as exc:  # noqa: BLE001
            err = str(exc)
        with self._cond:
            if session_id == self._session_id and err:
                self._rx_error = err
            self._cond.notify_all()

    def _rx_keepalive(self, sock: socket.socket, buf: bytearray, session_id: int) -> None:
        cseq = str(int(time.time() * 1000) % 1000000)
        self._send_raw(sock, "OPTIONS", self.url, {}, seq=cseq)
        deadline = time.monotonic() + self.timeout
        status, headers, _ = self._wait_response(buf, sock, deadline, session_id)
        if status == 401:
            challenge = headers.get("www-authenticate", [""])[0]
            auth = self._digest_header("OPTIONS", self.url, challenge)
            self._send_raw(sock, "OPTIONS", self.url, {"Authorization": auth}, seq=cseq + "1")
            deadline = time.monotonic() + self.timeout
            status, headers, _ = self._wait_response(buf, sock, deadline, session_id)
        if status >= 400:
            raise RTSPError(f"RTSP 保活失败 {status}")

    # ------------------------------------------------------------ 读取
    def clear_buffer(self) -> None:
        """丢弃已缓冲但尚未读取的帧。"""
        with self._cond:
            self._frames_dropped += len(self._frames)
            self._frames.clear()
            self._cond.notify_all()

    def read_frame_record(self, timeout: float = 5.0, latest: bool = True) -> FrameRecord | None:
        """读取一帧。latest=True 返回最新帧并丢弃积压；False 顺序返回最早帧。"""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                if not self._opened and not self._frames:
                    raise RTSPError("RTSP 会话未打开")
                if self._frames:
                    if latest:
                        rec = self._frames[-1]
                        self._frames_dropped += len(self._frames) - 1
                        self._frames.clear()
                    else:
                        rec = self._frames.popleft()
                    return rec
                if self._rx_error:
                    raise RTSPError(f"RTSP 接收已停止: {self._rx_error}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(min(remaining, 0.2))

    def read_frame(self, timeout: float = 5.0, latest: bool = True) -> bytes | None:
        rec = self.read_frame_record(timeout=timeout, latest=latest)
        return rec.data if rec is not None else None

    # ------------------------------------------------------------ 关闭
    def close(self, timeout: float = 5.0) -> bool:
        """关闭并等待接收线程退出。返回是否干净退出；未退出时保留引用并拒绝重开。"""
        sock = self.sock
        self._opened = False
        self._session_id += 1          # 旧线程从此不再影响会话状态
        stop = self._rx_stop
        if stop is not None:
            stop.set()
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        thread = self._rx_thread
        if thread is not None:
            thread.join(timeout)
        clean = thread is None or not thread.is_alive()
        if not clean:
            self._rx_error = self._rx_error or "接收线程未退出"
            # 保留线程引用，open() 会拒绝
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            self.sock = None
            return False
        self._rx_thread = None
        self._rx_stop = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        self.sock = None
        self._reset_comms()
        return True

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


def decode_ad(frame: bytes):
    """兼容旧接口：把平面数据还原为 array('H')。"""
    from .live import decode_ad as _decode
    return _decode(frame)
