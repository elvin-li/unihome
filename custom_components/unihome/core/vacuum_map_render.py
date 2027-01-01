"""Render decoded Xiaomi vacuum raster maps as PNG images."""
from __future__ import annotations

import base64
import binascii
import struct
import zlib
from collections.abc import Mapping, Sequence
from io import BytesIO
from typing import Any

from unihome.core.values import finite_number as _finite_number

_MAX_SIDE = 4096
_MAX_PIXELS = 8_000_000
_BACKGROUND = (247, 248, 250)
_WALL = (91, 112, 146)
_ROOMS = (
    (92, 147, 238),
    (125, 170, 249),
    (157, 190, 250),
    (192, 215, 252),
)


class VacuumMapRenderError(ValueError):
    """The decoded map has no safe, renderable raster grid."""


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= _MAX_SIDE:
        raise VacuumMapRenderError(f"invalid {name}")
    return value


def _decode_grid(value: Any, expected: int) -> bytes:
    if not isinstance(value, str) or not value.strip():
        raise VacuumMapRenderError("missing map grid")
    try:
        compressed = base64.b64decode(value, validate=True)
        inflater = zlib.decompressobj()
        grid = inflater.decompress(compressed, expected + 1)
    except (binascii.Error, ValueError, zlib.error) as exc:
        raise VacuumMapRenderError("invalid map grid") from exc
    if len(grid) != expected or not inflater.eof or inflater.unused_data:
        raise VacuumMapRenderError("invalid map grid size")
    return grid


def _encode_rgb_png(width: int, height: int, rgb: bytes | bytearray) -> bytes:
    stride = width * 3
    raw = bytearray((stride + 1) * height)
    for y in range(height):
        dst = y * (stride + 1)
        raw[dst] = 0
        src = y * stride
        raw[dst + 1 : dst + 1 + stride] = rgb[src : src + stride]

    def chunk(kind: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(kind)
        crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _render_map_png_stdlib(
    width: int,
    height: int,
    scale: int,
    grid: bytes,
    palette: bytes,
    map_data: Mapping[str, Any],
    *,
    show_robot: bool,
    show_dock: bool,
) -> bytes:
    out_w = width * scale
    out_h = height * scale
    color_lut = [bytes(palette[i * 3 : i * 3 + 3]) * scale for i in range(256)]
    buf = bytearray(out_w * out_h * 3)
    row_bytes = out_w * 3
    for src_y in range(height):
        row_start = src_y * width
        line = b"".join(color_lut[b] for b in grid[row_start : row_start + width])
        base_y = (height - 1 - src_y) * scale
        for dy in range(scale):
            off = (base_y + dy) * row_bytes
            buf[off : off + row_bytes] = line

    origin_x = _finite_number(map_data.get("origin_x"))
    origin_y = _finite_number(map_data.get("origin_y"))
    resolution = _finite_number(map_data.get("resolution"))
    if origin_x is not None and origin_y is not None and resolution and resolution > 0:

        def point(x: Any, y: Any) -> tuple[int, int] | None:
            px, py = _finite_number(x), _finite_number(y)
            if px is None or py is None:
                return None
            return (
                int(round((px - origin_x) / resolution * scale)),
                int(round(out_h - 1 - (py - origin_y) / resolution * scale)),
            )

        def fill_rect(cx: int, cy: int, radius: int, color: tuple[int, int, int]) -> None:
            x0, x1 = max(0, cx - radius), min(out_w - 1, cx + radius)
            y0, y1 = max(0, cy - radius), min(out_h - 1, cy + radius)
            if x0 > x1 or y0 > y1:
                return
            span = bytes(color) * (x1 - x0 + 1)
            for y in range(y0, y1 + 1):
                off = (y * out_w + x0) * 3
                buf[off : off + len(span)] = span

        if show_dock and map_data.get("have_pile"):
            dock = point(map_data.get("pile_x"), map_data.get("pile_y"))
            if dock is not None:
                fill_rect(dock[0], dock[1], max(4, 3 * scale), (61, 75, 97))
        position = map_data.get("position")
        if show_robot and isinstance(position, Mapping):
            robot = point(position.get("x"), position.get("y"))
            if robot is not None:
                outer = max(5, 4 * scale)
                inner = max(1, outer - max(1, scale))
                fill_rect(robot[0], robot[1], outer, (50, 89, 160))
                fill_rect(robot[0], robot[1], inner, (255, 255, 255))

    return _encode_rgb_png(out_w, out_h, buf)


def render_map_png(
    map_data: Mapping[str, Any],
    *,
    scale: int = 2,
    show_robot: bool = True,
    show_dock: bool = True,
    show_zones: bool = True,
) -> bytes:
    """Render a bounded MIoT palette grid and optional position/zone overlays."""
    width = _positive_int(map_data.get("width"), "map width")
    height = _positive_int(map_data.get("height"), "map height")
    if width * height > _MAX_PIXELS or isinstance(scale, bool) or scale not in (1, 2, 3, 4):
        raise VacuumMapRenderError("map dimensions are too large")
    grid = _decode_grid(map_data.get("map_data"), width * height)

    room_slots: dict[int, int] = {}
    raw_rooms = map_data.get("map_room_info")
    if isinstance(raw_rooms, Sequence) and not isinstance(raw_rooms, (str, bytes)):
        for room in raw_rooms:
            if not isinstance(room, Mapping):
                continue
            grid_id, color = room.get("grid_id"), room.get("color")
            if type(grid_id) is int and 2 <= grid_id <= 255 and type(color) is int:
                room_slots[grid_id] = color

    palette = bytearray(256 * 3)
    palette[0:3] = bytes(_BACKGROUND)
    palette[3:6] = bytes(_WALL)
    for grid_id in range(2, 256):
        color = _ROOMS[(room_slots.get(grid_id, grid_id) - 1) % len(_ROOMS)]
        palette[grid_id * 3 : grid_id * 3 + 3] = bytes(color)

    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return _render_map_png_stdlib(
            width,
            height,
            scale,
            grid,
            bytes(palette),
            map_data,
            show_robot=show_robot,
            show_dock=show_dock,
        )

    image = Image.frombytes("P", (width, height), grid)
    image.putpalette(bytes(palette))
    image = image.convert("RGB").transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    if scale != 1:
        image = image.resize((width * scale, height * scale), Image.Resampling.NEAREST)

    origin_x = _finite_number(map_data.get("origin_x"))
    origin_y = _finite_number(map_data.get("origin_y"))
    resolution = _finite_number(map_data.get("resolution"))
    if origin_x is not None and origin_y is not None and resolution and resolution > 0:
        draw = ImageDraw.Draw(image, "RGBA")

        def point(x: Any, y: Any) -> tuple[float, float] | None:
            px, py = _finite_number(x), _finite_number(y)
            if px is None or py is None:
                return None
            return (
                (px - origin_x) / resolution * scale,
                image.height - 1 - (py - origin_y) / resolution * scale,
            )

        if show_zones:
            regions = map_data.get("fb_regions")
            if isinstance(regions, Sequence) and not isinstance(regions, (str, bytes)):
                for region in regions:
                    raw = region.get("fb_point") if isinstance(region, Mapping) else None
                    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
                        continue
                    polygon = [point(raw[i], raw[i + 1]) for i in range(0, len(raw) - 1, 2)]
                    if len(polygon) >= 3 and all(p is not None for p in polygon):
                        draw.polygon(polygon, fill=(255, 78, 100, 72), outline=(255, 78, 100, 255))
        if show_dock and map_data.get("have_pile"):
            dock = point(map_data.get("pile_x"), map_data.get("pile_y"))
            if dock is not None:
                radius = max(4, 3 * scale)
                draw.rectangle(
                    (dock[0] - radius, dock[1] - radius, dock[0] + radius, dock[1] + radius),
                    fill=(61, 75, 97, 255),
                )
        position = map_data.get("position")
        if show_robot and isinstance(position, Mapping):
            robot = point(position.get("x"), position.get("y"))
            if robot is not None:
                radius = max(5, 4 * scale)
                draw.ellipse(
                    (robot[0] - radius, robot[1] - radius, robot[0] + radius, robot[1] + radius),
                    fill=(255, 255, 255, 255),
                    outline=(50, 89, 160, 255),
                    width=max(1, scale),
                )

    output = BytesIO()
    image.save(output, format="PNG", optimize=False)
    return output.getvalue()
