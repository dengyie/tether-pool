"""Pure-Python ISO/IEC 18004 QR Code encoder outputting inline SVG.

Checked the awesome-ui registry (tools/query_registry.py --search qr/qrcode/二维码
and vanilla/UiIcon.js): no QR code component or qrcode glyph exists there
(TicketStub #270 is a decorative event ticket stub), so this module provides a
zero-dependency standard-library encoder without calling any external image API.
"""

from __future__ import annotations

import html
from typing import List, Tuple

_ALIGN_POS: dict[int, Tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
    13: (6, 34, 62),
    14: (6, 26, 46, 66),
    15: (6, 26, 48, 70),
    16: (6, 26, 50, 74),
    17: (6, 30, 54, 78),
    18: (6, 30, 56, 82),
    19: (6, 30, 58, 86),
    20: (6, 34, 62, 90),
}

# (ecc_codewords_per_block, num_blocks)
_ECC_M: dict[int, Tuple[int, int]] = {
    1: (10, 1), 2: (16, 1), 3: (26, 1), 4: (18, 2), 5: (24, 2),
    6: (16, 4), 7: (18, 4), 8: (22, 4), 9: (22, 5), 10: (26, 5),
    11: (30, 5), 12: (22, 8), 13: (22, 9), 14: (24, 9), 15: (24, 10),
    16: (28, 10), 17: (28, 11), 18: (26, 13), 19: (26, 14), 20: (26, 16),
}

_ECC_L: dict[int, Tuple[int, int]] = {
    1: (7, 1), 2: (10, 1), 3: (15, 1), 4: (20, 1), 5: (26, 1),
    6: (18, 2), 7: (20, 2), 8: (24, 2), 9: (30, 2), 10: (18, 4),
    11: (20, 4), 12: (24, 4), 13: (26, 4), 14: (30, 4), 15: (22, 6),
    16: (24, 6), 17: (28, 6), 18: (30, 6), 19: (28, 7), 20: (28, 8),
}

# ISO/IEC 18004 format info: M -> 0 (00), L -> 1 (01)
_ECL_TABLES = {
    'M': (0, _ECC_M),
    'L': (1, _ECC_L),
}


def _raw_modules(ver: int) -> int:
    res = (16 * ver + 128) * ver + 64
    if ver >= 2:
        k = ver // 7 + 2
        res -= (25 * k - 10) * k - 55
    if ver >= 7:
        res -= 36
    return res


def _data_capacity_bytes(ver: int, ecl: str) -> Tuple[int, int, int, int]:
    """Return (total_codewords, data_codewords, ec_per_block, num_blocks)."""
    _, table = _ECL_TABLES[ecl]
    ec, nb = table[ver]
    total_cw = _raw_modules(ver) // 8
    data_cw = total_cw - ec * nb
    return total_cw, data_cw, ec, nb


def _select_version_and_ecl(payload_len: int, ecl: str = 'auto') -> Tuple[int, str]:
    candidates: List[Tuple[str, range]]
    if ecl == 'auto':
        candidates = [('M', range(1, 15)), ('L', range(1, 21))]
    elif ecl in _ECL_TABLES:
        candidates = [(ecl, range(1, 21))]
    else:
        raise ValueError(f'unsupported error correction level: {ecl}')

    for level, vers in candidates:
        for ver in vers:
            _, data_cw, _, _ = _data_capacity_bytes(ver, level)
            cc_bits = 8 if ver <= 9 else 16
            if 4 + cc_bits + 8 * payload_len <= data_cw * 8:
                return ver, level
    raise ValueError('payload exceeds QR capacity')


def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        if (y >> i) & 1:
            z ^= x
    return z


def _rs_divisor(degree: int) -> List[int]:
    poly = [1]
    root = 1
    for _ in range(degree):
        nxt = [0] * (len(poly) + 1)
        for idx, coef in enumerate(poly):
            nxt[idx] ^= coef
            nxt[idx + 1] ^= _gf_mul(coef, root)
        poly = nxt
        root = _gf_mul(root, 2)
    return poly[1:]


def _rs_remainder(data: List[int], div: List[int]) -> List[int]:
    res = [0] * len(div)
    for b in data:
        factor = b ^ res.pop(0)
        res.append(0)
        for idx, coef in enumerate(div):
            res[idx] ^= _gf_mul(coef, factor)
    return res


def _encode_data_codewords(raw: bytes, ver: int, data_cw: int) -> List[int]:
    bits: List[int] = []

    def push_bits(val: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((val >> shift) & 1)

    push_bits(4, 4)  # Byte mode indicator
    push_bits(len(raw), 8 if ver <= 9 else 16)
    for b in raw:
        push_bits(b, 8)

    cap_bits = data_cw * 8
    term_len = min(4, cap_bits - len(bits))
    bits.extend([0] * term_len)
    if len(bits) % 8:
        bits.extend([0] * (8 - len(bits) % 8))

    out = [0] * (len(bits) // 8)
    for idx in range(0, len(bits), 8):
        val = 0
        for off in range(8):
            val = (val << 1) | bits[idx + off]
        out[idx // 8] = val

    pad = 0xEC
    while len(out) < data_cw:
        out.append(pad)
        pad = 0x11 if pad == 0xEC else 0xEC
    return out


def _add_ecc_and_interleave(data: List[int], total_cw: int, ec: int, nb: int) -> List[int]:
    short_len = total_cw // nb
    num_long = total_cw % nb
    num_short = nb - num_long
    div = _rs_divisor(ec)

    blocks_data: List[List[int]] = []
    blocks_ecc: List[List[int]] = []
    pos = 0
    for idx in range(nb):
        dlen = short_len - ec + (0 if idx < num_short else 1)
        blk = data[pos:pos + dlen]
        pos += dlen
        blocks_data.append(blk)
        blocks_ecc.append(_rs_remainder(blk, div))

    res: List[int] = []
    max_data_len = short_len - ec + (1 if num_long else 0)
    for i in range(max_data_len):
        for blk in blocks_data:
            if i < len(blk):
                res.append(blk[i])
    for i in range(ec):
        for blk in blocks_ecc:
            res.append(blk[i])
    return res


def _bch_type_info(ecl_bits: int, mask: int) -> int:
    data = (ecl_bits << 3) | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _bch_version_info(ver: int) -> int:
    rem = ver
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (ver << 12) | rem


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _write_format_info(grid: List[List[bool]], size: int, ecl_bits: int, mask: int) -> None:
    bits = _bch_type_info(ecl_bits, mask)
    for i in range(15):
        mod = bool((bits >> i) & 1)
        # Vertical copy
        if i < 6:
            grid[i][8] = mod
        elif i < 8:
            grid[i + 1][8] = mod
        else:
            grid[size - 15 + i][8] = mod
        # Horizontal copy
        if i < 8:
            grid[8][size - 1 - i] = mod
        elif i == 8:
            grid[8][7] = mod
        else:
            grid[8][14 - i] = mod
    grid[size - 8][8] = True


def _penalty_score(grid: List[List[bool]]) -> int:
    size = len(grid)
    score = 0

    # N1: 5+ same-color adjacent modules in rows and columns
    for r in range(size):
        row = grid[r]
        run_color = row[0]
        run_len = 1
        runs = []
        for c in range(1, size):
            if row[c] == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                runs.append((run_color, run_len))
                run_color = row[c]
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
        runs.append((run_color, run_len))
        # N3 on rows: 1:1:3:1:1 dark:light:dark:light:dark with >=4 light on either side
        for idx in range(len(runs) - 4):
            c0, n0 = runs[idx]
            c1, n1 = runs[idx + 1]
            c2, n2 = runs[idx + 2]
            c3, n3 = runs[idx + 3]
            c4, n4 = runs[idx + 4]
            if c0 and not c1 and c2 and not c3 and c4 and n0 == n1 == n3 == n4 and n2 == 3 * n0:
                left_ok = (idx == 0) or (not runs[idx - 1][0] and runs[idx - 1][1] >= 4 * n0)
                right_ok = (idx + 5 == len(runs)) or (not runs[idx + 5][0] and runs[idx + 5][1] >= 4 * n0)
                if left_ok or right_ok:
                    score += 40

    for c in range(size):
        run_color = grid[0][c]
        run_len = 1
        runs = []
        for r in range(1, size):
            cell = grid[r][c]
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                runs.append((run_color, run_len))
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)
        runs.append((run_color, run_len))
        for idx in range(len(runs) - 4):
            c0, n0 = runs[idx]
            c1, n1 = runs[idx + 1]
            c2, n2 = runs[idx + 2]
            c3, n3 = runs[idx + 3]
            c4, n4 = runs[idx + 4]
            if c0 and not c1 and c2 and not c3 and c4 and n0 == n1 == n3 == n4 and n2 == 3 * n0:
                left_ok = (idx == 0) or (not runs[idx - 1][0] and runs[idx - 1][1] >= 4 * n0)
                right_ok = (idx + 5 == len(runs)) or (not runs[idx + 5][0] and runs[idx + 5][1] >= 4 * n0)
                if left_ok or right_ok:
                    score += 40

    # N2: 2x2 same-color blocks
    for r in range(size - 1):
        r0 = grid[r]
        r1 = grid[r + 1]
        for c in range(size - 1):
            v = r0[c]
            if v == r0[c + 1] == r1[c] == r1[c + 1]:
                score += 3

    # N4: dark module ratio deviation from 50%
    dark = sum(1 for row in grid for cell in row if cell)
    total = size * size
    pct_diff = abs(dark * 20 - total * 10)  # steps of 5% scaled by total
    k = pct_diff // total
    score += int(k) * 10
    return score


def qr_matrix(text: str, *, ecl: str = 'auto') -> List[List[bool]]:
    """Encode UTF-8 text into a boolean QR module matrix (True = dark)."""
    raw = str(text).encode('utf-8')
    ver, chosen_ecl = _select_version_and_ecl(len(raw), ecl=ecl)
    ecl_bits, _ = _ECL_TABLES[chosen_ecl]
    total_cw, data_cw, ec, nb = _data_capacity_bytes(ver, chosen_ecl)

    data_cw_list = _encode_data_codewords(raw, ver, data_cw)
    all_cw = _add_ecc_and_interleave(data_cw_list, total_cw, ec, nb)

    size = ver * 4 + 17
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    # Timing patterns (drawn first; finders/alignments draw cleanly over intersections)
    for i in range(8, size - 8):
        set_func(6, i, i % 2 == 0)
        set_func(i, 6, i % 2 == 0)

    # 3 finder patterns + 1-module white separators
    for r0, c0 in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                dark = (0 <= dr <= 6 and 0 <= dc <= 6
                        and (dr in (0, 6) or dc in (0, 6)
                             or (2 <= dr <= 4 and 2 <= dc <= 4)))
                set_func(r0 + dr, c0 + dc, dark)

    # Alignment patterns
    pos = _ALIGN_POS[ver]
    if pos:
        max_pos = pos[-1]
        for ar in pos:
            for ac in pos:
                if ((ar == 6 and ac == 6)
                        or (ar == 6 and ac == max_pos)
                        or (ar == max_pos and ac == 6)):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        set_func(ar + dr, ac + dc, max(abs(dr), abs(dc)) != 1)

    # Reserve format info + fixed dark module
    for i in range(15):
        vr = i if i < 6 else (i + 1 if i < 8 else size - 15 + i)
        set_func(vr, 8, False)
        hc = (size - 1 - i) if i < 8 else (7 if i == 8 else 14 - i)
        set_func(8, hc, False)
    set_func(size - 8, 8, True)

    # Version info for V7+
    if ver >= 7:
        vbits = _bch_version_info(ver)
        for i in range(18):
            mod = bool((vbits >> i) & 1)
            set_func(i // 3, size - 11 + i % 3, mod)
            set_func(size - 11 + i % 3, i // 3, mod)

    # Place data + ECC bits in 2-column zigzag skipping col 6
    bit_idx = 0
    total_bits = len(all_cw) * 8
    up = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        for i in range(size):
            r = (size - 1 - i) if up else i
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    dark = False
                    if bit_idx < total_bits:
                        dark = bool((all_cw[bit_idx >> 3] >> (7 - (bit_idx & 7))) & 1)
                        bit_idx += 1
                    modules[r][c] = dark
        up = not up
        col -= 2

    # Choose lowest-penalty mask
    best_grid: List[List[bool]] | None = None
    best_score = 10**9
    for mask in range(8):
        cand = [
            [
                modules[r][c] if is_func[r][c] else (modules[r][c] ^ _mask_bit(mask, r, c))
                for c in range(size)
            ]
            for r in range(size)
        ]
        _write_format_info(cand, size, ecl_bits, mask)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_grid = cand

    assert best_grid is not None
    return best_grid


def qr_svg(text: str, *, label: str = '订阅二维码', size: int = 196,
           margin: int = 4, cls: str = 'qr-code') -> str:
    """Render UTF-8 text as a crisp self-contained inline <svg> QR Code."""
    matrix = qr_matrix(text)
    n = len(matrix)
    vb = n + 2 * margin
    parts: List[str] = []
    for y, row in enumerate(matrix):
        x = 0
        while x < n:
            if not row[x]:
                x += 1
                continue
            x0 = x
            while x < n and row[x]:
                x += 1
            w = x - x0
            parts.append(f'M{x0 + margin} {y + margin}h{w}v1h-{w}z')
    d = ''.join(parts)
    esc_label = html.escape(label, quote=True)
    esc_cls = html.escape(cls, quote=True)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'width="{int(size)}" height="{int(size)}" class="{esc_cls}" '
        f'role="img" aria-label="{esc_label}" shape-rendering="crispEdges">'
        f'<rect width="{vb}" height="{vb}" fill="#fff"/>'
        f'<path fill="#111" d="{d}"/></svg>'
    )
