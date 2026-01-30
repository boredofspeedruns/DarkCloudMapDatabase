#!/usr/bin/env python3
import argparse
import re
import struct
from pathlib import Path
from typing import Optional, Dict, Tuple

from PIL import Image, ImageEnhance

CELL = struct.Struct("<4I")  # roomId, add, w2, w3


def parse_int(s: str) -> int:
    s = s.strip().lower()
    return int(s, 16) if s.startswith("0x") else int(s)


def load_tileset(path: Path, tile_w: int, tile_h: int) -> Tuple[Image.Image, int, int]:
    ts = Image.open(path).convert("RGBA")

    atlas_w = 8 * tile_w
    atlas_h = (ts.height // tile_h) * tile_h
    ts = ts.crop((0, 0, atlas_w, atlas_h)).convert("RGBA")

    cols = 8
    rows = ts.height // tile_h
    return ts, cols, rows


def get_tile(ts: Image.Image, cols: int, tile_w: int, tile_h: int, tile_id: int) -> Image.Image:
    x = (tile_id % cols) * tile_w
    y = (tile_id // cols) * tile_h
    return ts.crop((x, y, x + tile_w, y + tile_h))


def detect_frame_room_id(cells_data: bytes, grid: int) -> Optional[int]:
    border_indices = []

    # top + bottom rows
    for x in range(grid):
        border_indices.append(x)
        border_indices.append((grid - 1) * grid + x)

    # left + right cols
    for y in range(grid):
        border_indices.append(y * grid)
        border_indices.append(y * grid + (grid - 1))

    counts: Dict[int, int] = {}
    for idx in border_indices:
        roomId, add, w2, w3 = CELL.unpack_from(cells_data, idx * 16)
        if roomId == 0xFFFFFFFF:
            continue
        counts[roomId] = counts.get(roomId, 0) + 1

    if not counts:
        return None

    rid, c = max(counts.items(), key=lambda kv: kv[1])
    return rid if c >= grid else None


def unpack_reveal(path: Path, grid: int) -> Tuple[int, ...]:
    b = path.read_bytes()
    expected = grid * grid * 4
    if len(b) != expected:
        raise SystemExit(f"{path.name} size mismatch: got {len(b)} bytes, expected {expected}")
    return struct.unpack("<" + "I" * (grid * grid), b)


def render_single(
    *,
    variation: int,
    cells_path: Path,
    room_path: Path,
    reveal_path: Optional[Path],
    tileset: Image.Image,
    cols: int,
    rows: int,
    out_layout: Path,
    out_revealed: Path,
    grid: int,
    tile_w: int,
    tile_h: int,
    scale: int,
    room_stride: int,
    frame_room: Optional[int],
    dim: float,
    hide_unrevealed: bool,
    render_revealed: bool,
) -> None:
    cells_data = cells_path.read_bytes()
    if len(cells_data) != grid * grid * 16:
        raise SystemExit(f"{cells_path.name} size mismatch: got {len(cells_data)} bytes, expected {grid*grid*16}")

    room_data = room_path.read_bytes()

    max_tile_id = cols * rows - 1

    def should_skip(roomId: int) -> bool:
        return roomId == 0xFFFFFFFF or (frame_room is not None and roomId == frame_room)

    room_ids = []
    for i in range(grid * grid):
        roomId, add, w2, w3 = CELL.unpack_from(cells_data, i * 16)
        if should_skip(roomId):
            continue
        room_ids.append(roomId)

    max_room = max(room_ids) if room_ids else -1
    if max_room >= 0:
        needed = (max_room + 1) * room_stride + 2
        if len(room_data) < needed:
            raise SystemExit(
                f"{room_path.name} too small for max_room={max_room}. "
                f"Need at least {needed} bytes, got {len(room_data)}."
            )

    def room_base_index(roomId: int) -> int:
        off = roomId * room_stride
        return struct.unpack_from("<H", room_data, off)[0]

    base_img = Image.new("RGBA", (grid * tile_w, grid * tile_h), (0, 0, 0, 0))

    for idx in range(grid * grid):
        roomId, add, w2, w3 = CELL.unpack_from(cells_data, idx * 16)
        if should_skip(roomId):
            continue

        base = room_base_index(roomId)
        tile_index = base + (add & 0xFFFF)
        if not (0 <= tile_index <= max_tile_id):
            continue

        tile = get_tile(tileset, cols, tile_w, tile_h, tile_index)
        x = (idx % grid) * tile_w
        y = (idx // grid) * tile_h
        base_img.alpha_composite(tile, (x, y))

    out_img = base_img.resize((base_img.width * scale, base_img.height * scale), resample=Image.NEAREST) if scale != 1 else base_img
    out_layout.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(out_layout)

    if not render_revealed:
        return

    if reveal_path is None or not reveal_path.exists():
        return

    reveal = unpack_reveal(reveal_path, grid)

    img2 = Image.new("RGBA", base_img.size, (0, 0, 0, 0))

    for idx in range(grid * grid):
        roomId, add, w2, w3 = CELL.unpack_from(cells_data, idx * 16)
        if should_skip(roomId):
            continue

        base = room_base_index(roomId)
        tile_index = base + (add & 0xFFFF)
        if not (0 <= tile_index <= max_tile_id):
            continue

        tile = get_tile(tileset, cols, tile_w, tile_h, tile_index)

        if reveal[idx] == 0:
            if hide_unrevealed:
                continue
            tile = ImageEnhance.Brightness(tile).enhance(max(0.0, min(1.0, dim)))

        x = (idx % grid) * tile_w
        y = (idx // grid) * tile_h
        img2.alpha_composite(tile, (x, y))

    img2 = img2.resize((img2.width * scale, img2.height * scale), resample=Image.NEAREST) if scale != 1 else img2
    out_revealed.parent.mkdir(parents=True, exist_ok=True)
    img2.save(out_revealed)


def main():
    ap = argparse.ArgumentParser(description="Batch render Dark Cloud minimaps from ./output to ./maps (revealed opt-in)")
    ap.add_argument("--input", type=Path, default=Path("output"))
    ap.add_argument("--maps", type=Path, default=Path("maps"))
    ap.add_argument("--tileset", type=Path, default=Path("tileset.png"))

    ap.add_argument("--grid", type=int, default=20)
    ap.add_argument("--tile-w", type=int, default=16)
    ap.add_argument("--tile-h", type=int, default=16)
    ap.add_argument("--scale", type=int, default=4)

    ap.add_argument("--room-stride", type=parse_int, default=0x1D0)

    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--only", type=str, default=None, help="Render only a single variation number (e.g. 1234)")

    ap.add_argument("--render-revealed", action="store_true", help="Also render *_revealed.png when reveal flags exist.")
    ap.add_argument("--dim", type=float, default=0.25)
    ap.add_argument("--hide-unrevealed", action="store_true")

    ap.add_argument("--no-skip-frame", action="store_true", help="Do not auto-skip the UI/frame roomId on borders.")
    ap.add_argument("--skip-roomid", type=parse_int, default=None, help="Manually skip a roomId (overrides auto).")

    args = ap.parse_args()

    if not args.input.exists():
        raise SystemExit(f"Input dir not found: {args.input}")
    if not args.tileset.exists():
        raise SystemExit(f"Tileset not found: {args.tileset}")

    tileset, cols, rows = load_tileset(args.tileset, args.tile_w, args.tile_h)

    rx = re.compile(r"^(\d+)_cells\.bin$", re.IGNORECASE)

    if args.only is not None:
        v = int(args.only)
        candidates = [args.input / f"{v}_cells.bin"]
        if not candidates[0].exists():
            raise SystemExit(f"Missing {v}_cells.bin in {args.input}")
    else:
        candidates = sorted(args.input.glob("*_cells.bin"))

    rendered = 0
    skipped = 0
    missing = 0

    for cells_path in candidates:
        m = rx.match(cells_path.name)
        if not m:
            continue
        v = int(m.group(1))

        room_path = args.input / f"{v}_roomtable.bin"
        reveal_path = args.input / f"{v}_reveal_flags.bin"

        if not room_path.exists():
            print(f"[!] Missing roomtable for {v}: {room_path.name}")
            missing += 1
            continue

        out_layout = args.maps / f"{v}_layout.png"
        out_revealed = args.maps / f"{v}_revealed.png"

        if args.skip_existing:
            if args.render_revealed:
                if out_layout.exists() and out_revealed.exists():
                    skipped += 1
                    continue
            else:
                if out_layout.exists():
                    skipped += 1
                    continue

        cells_data = cells_path.read_bytes()
        frame_room = None
        if args.skip_roomid is not None:
            frame_room = args.skip_roomid
        elif not args.no_skip_frame:
            frame_room = detect_frame_room_id(cells_data, args.grid)

        try:
            render_single(
                variation=v,
                cells_path=cells_path,
                room_path=room_path,
                reveal_path=reveal_path if reveal_path.exists() else None,
                tileset=tileset,
                cols=cols,
                rows=rows,
                out_layout=out_layout,
                out_revealed=out_revealed,
                grid=args.grid,
                tile_w=args.tile_w,
                tile_h=args.tile_h,
                scale=args.scale,
                room_stride=args.room_stride,
                frame_room=frame_room,
                dim=args.dim,
                hide_unrevealed=args.hide_unrevealed,
                render_revealed=args.render_revealed,
            )
            rendered += 1
            if rendered % 200 == 0:
                print(f"[+] Rendered {rendered} layouts...")
        except Exception as e:
            print(f"[!] Failed {v}: {e}")

    print(f"[+] Done. rendered={rendered} skipped={skipped} missing={missing}")
    print(f"[+] Output in: {args.maps.resolve()}")


if __name__ == "__main__":
    main()