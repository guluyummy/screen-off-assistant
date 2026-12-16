# -*- coding: utf-8 -*-
"""生成应用图标 app.ico（纯标准库：手写 PNG + ICO 容器）"""
import math
import os
import struct
import zlib


def _rounded_rect_inside(x, y, w, h, r):
    dx = abs(x - w / 2.0) - (w / 2.0 - r)
    dy = abs(y - h / 2.0) - (h / 2.0 - r)
    dx = max(dx, 0.0)
    dy = max(dy, 0.0)
    return math.hypot(dx, dy) <= r


def render(size):
    """返回 RGBA 字节流，size x size。"""
    ss = 3                       # 每像素 3x3 超采样，边缘更平滑
    inv = 1.0 / (ss * ss)
    c = size / 2.0

    # 月亮
    moon_cx, moon_cy = c - size * 0.02, c - size * 0.01
    moon_r = size * 0.30
    cut_cx, cut_cy = moon_cx + size * 0.145, moon_cy - size * 0.125
    cut_r = size * 0.265

    bg_top = (0x55, 0x92, 0xF0)
    bg_bot = (0x2E, 0x60, 0xB8)

    out = bytearray()
    for py in range(size):
        for px in range(size):
            bg_hit = 0
            moon_hit = 0
            for sy in range(ss):
                for sx in range(ss):
                    x = px + (sx + 0.5) / ss
                    y = py + (sy + 0.5) / ss
                    if not _rounded_rect_inside(x, y, size, size,
                                                size * 0.22):
                        continue
                    bg_hit += 1
                    d1 = math.hypot(x - moon_cx, y - moon_cy)
                    d2 = math.hypot(x - cut_cx, y - cut_cy)
                    if d1 <= moon_r and d2 > cut_r:
                        moon_hit += 1
            if bg_hit == 0:
                out += b"\x00\x00\x00\x00"
                continue
            # 背景竖向渐变
            t = py / max(1.0, size - 1.0)
            br = int(bg_top[0] + (bg_bot[0] - bg_top[0]) * t)
            bgc = int(bg_top[1] + (bg_bot[1] - bg_top[1]) * t)
            bb = int(bg_top[2] + (bg_bot[2] - bg_top[2]) * t)

            a_bg = bg_hit * inv
            a_moon = moon_hit * inv
            # 月亮覆盖在背景之上（纯白）
            r = 255 * a_moon + br * (a_bg - a_moon)
            g = 255 * a_moon + bgc * (a_bg - a_moon)
            b = 255 * a_moon + bb * (a_bg - a_moon)
            out += bytes((max(0, min(255, int(r))),
                          max(0, min(255, int(g))),
                          max(0, min(255, int(b))),
                          max(0, min(255, int(a_bg * 255)))))
    return bytes(out)


def png_bytes(size):
    raw = render(size)
    stride = size * 4
    rows = bytearray()
    for y in range(size):
        rows.append(0)                      # filter type 0
        rows += raw[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(rows), 9)) +
            chunk(b"IEND", b""))


def build_ico(path, sizes=(256, 128, 64, 48, 32, 16)):
    images = [(s, png_bytes(s)) for s in sizes]
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)
    offset = 6 + 16 * count
    entries = b""
    data = b""
    for s, blob in images:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32,
                               len(blob), offset)
        offset += len(blob)
        data += blob
    with open(path, "wb") as fh:
        fh.write(header + entries + data)
    return path


if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(here, "build", "app.ico")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    build_ico(out)
    print("icon ->", out, os.path.getsize(out), "bytes")

    # 同时导出 128px PNG 的 base64，供窗口标题栏使用（不依赖外部文件）
    import base64
    b64 = base64.b64encode(png_bytes(128)).decode("ascii")
    with open(os.path.join(here, "icon_data.py"), "w", encoding="utf-8") as fh:
        fh.write("# -*- coding: utf-8 -*-\n")
        fh.write('"""由 make_icon.py 自动生成，请勿手改。"""\n')
        fh.write("ICON_B64 = (\n")
        for i in range(0, len(b64), 80):
            fh.write('    "%s"\n' % b64[i:i + 80])
        fh.write(")\n")
    print("icon_data.py ->", len(b64), "chars")
