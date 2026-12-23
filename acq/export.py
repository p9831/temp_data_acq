from __future__ import annotations
import os
import struct
import tempfile
import numpy as np
from .util import ensure_dir


_TIFF_SHORT = 3


_TIFF_LONG = 4


def _atomic_write_bytes(path: str, data: bytes) -> str:
    directory = os.path.dirname(os.path.abspath(path)) or "."
    ensure_dir(directory)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-export-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return path


def _tiff_tag(tag: int, typ: int, count: int, value: int) -> bytes:
    """一条 IFD 记录；SHORT 时值写在 4 字节高位补零。"""
    if typ == _TIFF_SHORT:
        packed = struct.pack("<H", value & 0xFFFF) + b"\x00\x00"
    else:
        packed = struct.pack("<I", value & 0xFFFFFFFF)
    return struct.pack("<HHI", tag, typ, count) + packed


def tiff_bytes(array: np.ndarray) -> bytes:
    """把二维数组编码成无压缩单幅 TIFF（float32 或 uint16）。

    温度矩阵用 IEEE float32（SampleFormat=3），原始 AD 用 uint16（SampleFormat=1）。
    只有 2D 数据受支持；不做归一化、不取整（uint16 原样写出）。
    """
    arr = np.asarray(array)
    if arr.ndim != 2:
        raise ValueError(f"TIFF 导出只支持 2D 数组，当前 shape={arr.shape}")
    if arr.dtype.kind == "f":
        data = np.ascontiguousarray(arr, dtype="<f4").tobytes()
        bits, sample_format = 32, 3
    elif arr.dtype.kind in ("u", "i"):
        if arr.min() < 0:
            raise ValueError("整数 TIFF 只支持无符号（uint16）数据")
        data = np.ascontiguousarray(arr, dtype="<u2").tobytes()
        bits, sample_format = 16, 1
    else:
        raise TypeError(f"不支持的 TIFF 数据类型: {arr.dtype}")
    height, width = int(arr.shape[0]), int(arr.shape[1])
    data_offset = 8
    ifd_offset = data_offset + len(data)
    entries = [
        _tiff_tag(256, _TIFF_LONG, 1, width),              # ImageWidth
        _tiff_tag(257, _TIFF_LONG, 1, height),             # ImageLength
        _tiff_tag(258, _TIFF_SHORT, 1, bits),              # BitsPerSample
        _tiff_tag(259, _TIFF_SHORT, 1, 1),                 # Compression = none
        _tiff_tag(262, _TIFF_SHORT, 1, 1),                 # Photometric = BlackIsZero
        _tiff_tag(273, _TIFF_LONG, 1, data_offset),        # StripOffsets
        _tiff_tag(277, _TIFF_SHORT, 1, 1),                 # SamplesPerPixel
        _tiff_tag(278, _TIFF_LONG, 1, height),             # RowsPerStrip
        _tiff_tag(279, _TIFF_LONG, 1, len(data)),          # StripByteCounts
        _tiff_tag(284, _TIFF_SHORT, 1, 1),                 # PlanarConfiguration
        _tiff_tag(339, _TIFF_SHORT, 1, sample_format),     # SampleFormat
    ]
    entries.sort(key=lambda raw: struct.unpack("<H", raw[:2])[0])
    header = struct.pack("<2sHI", b"II", 42, ifd_offset)
    ifd = struct.pack("<H", len(entries)) + b"".join(entries) + struct.pack("<I", 0)
    return header + data + ifd


def read_tiff_array(path: str) -> np.ndarray:
    """读取 :func:`tiff_bytes` 写出的无压缩 TIFF（供测试/下游校验用）。"""
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"II":
        endian = "<"
    elif raw[:2] == b"MM":
        endian = ">"
    else:
        raise ValueError("不是 TIFF 文件")
    magic, ifd_offset = struct.unpack(endian + "HI", raw[2:8])
    if magic != 42:
        raise ValueError(f"TIFF magic 错误: {magic}")
    count = struct.unpack(endian + "H", raw[ifd_offset:ifd_offset + 2])[0]
    tags: dict[int, tuple[int, int, int, int]] = {}
    pos = ifd_offset + 2
    for _ in range(count):
        tag, typ, n, value = struct.unpack(endian + "HHII", raw[pos:pos + 12])
        tags[tag] = (typ, n, value, pos + 8)
        pos += 12
    width = tags[256][2]
    height = tags[257][2]
    bits = tags[258][2] & 0xFFFF
    offset = tags[273][2]
    sample_format = tags.get(339, (3, 1, 1, 0))[2] & 0xFFFF
    if sample_format == 3:
        dtype = np.dtype(endian + "f4")
    elif sample_format == 1:
        dtype = np.dtype(endian + "u2")
    else:
        raise ValueError(f"不支持的 TIFF SampleFormat: {sample_format}")
    nbytes = width * height * bits // 8
    return np.frombuffer(raw[offset:offset + nbytes], dtype=dtype).reshape(height, width).copy()


def export_tiff(array: np.ndarray, out_path: str) -> str:
    """把 2D 矩阵写成无压缩 TIFF（float32/uint16），返回输出路径。"""
    return _atomic_write_bytes(out_path, tiff_bytes(array))
