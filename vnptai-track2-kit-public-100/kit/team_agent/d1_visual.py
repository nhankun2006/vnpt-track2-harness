"""Bounded screenshot analysis for the D1 desktop resolver."""
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=64)
def _pixels(path, modified, size):
    import numpy as np
    from PIL import Image

    with Image.open(path) as image:
        if image.width * image.height > 4_000_000:
            raise ValueError("Desktop image exceeds the supported resolution")
        return np.array(image.convert("L"))


def pixels(path):
    stat = Path(path).stat()
    return _pixels(str(path), stat.st_mtime_ns, stat.st_size)


def crop(path, box):
    image = pixels(path)
    if (not isinstance(box, list) or len(box) != 4 or any(type(n) is not int for n in box)
            or not 0 <= box[0] < box[2] <= image.shape[1] or not 0 <= box[1] < box[3] <= image.shape[0]):
        raise ValueError(f"Invalid screenshot box {box}")
    x, y, right, bottom = box
    return image[y:bottom, x:right]


def ink(gray):
    import numpy as np

    # Estimate background from the rim; glyphs can be light or dark.
    rim = np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1]))
    bg = int(np.median(rim))
    light = bg < 125
    delta = gray.astype(np.int16) - bg if light else bg - gray.astype(np.int16)
    peak = np.percentile(delta[delta > 18], 85) if np.any(delta > 18) else 0
    return delta >= max(23, peak * 0.46), light


def _strong_ink(gray, light):
    import numpy as np

    rim = np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1]))
    bg = int(np.median(rim))
    threshold = bg + (255 - bg) * 0.72 if light else bg * 0.28
    return (gray >= threshold if light else gray <= threshold), int(threshold)


@lru_cache(maxsize=512)
def _template(path, modified, size, box):
    shape, light = ink(crop(path, list(box)))
    if shape.sum() < 12 or shape.mean() > 0.80 or min(shape.shape) < 4 or shape.size > 28000:
        raise ValueError(f"Text box {list(box)} does not contain a usable visual anchor")
    return shape, light


def template(path, box):
    stat = Path(path).stat()
    return _template(str(path), stat.st_mtime_ns, stat.st_size, tuple(box))


@lru_cache(maxsize=48)
def _masks(path, modified, size, light, threshold):
    gray = _pixels(path, modified, size)
    return tuple(gray >= level if light else gray <= level
                 for level in (threshold, threshold - 22, threshold + 22))


def similarity(path, sample, box, dx=0, dy=0):
    import numpy as np

    target, _ = template(sample, box)
    shift = [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy]
    try:
        actual, _ = ink(crop(path, shift))
    except ValueError:
        return 0.0
    union = np.count_nonzero(target | actual)
    return np.count_nonzero(target & actual) / union if union else 0.0


def _matches(screen, shape, roi, approximate):
    import numpy as np

    x0, y0, x1, y1 = roi
    h, w = shape.shape
    ah, aw = y1 - y0 - h + 1, x1 - x0 - w + 1
    if ah <= 0 or aw <= 0:
        return []
    ys, xs = np.nonzero(shape)
    count = 10 if approximate else 17
    indices = np.linspace(0, len(ys) - 1, min(count, len(ys)), dtype=int)
    votes = np.zeros((ah, aw), dtype=np.uint8)
    for idx in indices:
        y, x = ys[idx] + y0, xs[idx] + x0
        votes += screen[y:y + ah, x:x + aw]
    bg_ys, bg_xs = np.nonzero(~shape)
    bg_count = min(6 if approximate else 12, len(bg_ys))
    if bg_count:
        bg_indices = np.linspace(0, len(bg_ys) - 1, bg_count, dtype=int)
        for idx in bg_indices:
            y, x = bg_ys[idx] + y0, bg_xs[idx] + x0
            votes += ~screen[y:y + ah, x:x + aw]
    need = len(indices) + bg_count - (3 if approximate else 0)
    yy, xx = np.nonzero(votes >= need)
    # Solid backgrounds and common short fragments do not provide useful anchors.
    if len(xx) > 3200:
        return []
    result = []
    for y, x in zip(yy + y0, xx + x0):
        actual = screen[y:y + h, x:x + w]
        if approximate:
            overlap = np.count_nonzero(actual & shape)
            score = overlap / (np.count_nonzero(actual) + len(ys) - overlap)
            if score >= 0.79:
                result.append((float(score), int(x), int(y)))
        elif np.array_equal(actual, shape):
            result.append((1.0, int(x), int(y)))
    return result


def matches(path, sample, box, *, roi=None, approximate=False):
    """Return non-overlapping matches with confidence, bounded by viewport and template size."""
    import numpy as np

    shape, light = template(sample, box)
    stat = Path(path).stat()
    source = crop(sample, box)
    threshold = int(source[shape].min() if light else source[shape].max())
    masks = _masks(str(path), stat.st_mtime_ns, stat.st_size, light, threshold)
    screen = pixels(path)
    height, width = screen.shape
    x0, y0, x1, y1 = roi or (0, 0, width, height)
    area = max(x0, 0), max(y0, 0), min(x1, width), min(y1, height)
    hits = []
    for mask in masks:
        hits.extend(_matches(mask, shape, area, False))
    if not approximate:
        # Identity always requires the complete independently normalized glyph mask.
        h, w = shape.shape
        hits = [hit for hit in set(hits)
                if np.array_equal(ink(screen[hit[2]:hit[2] + h, hit[1]:hit[1] + w])[0], shape)]
        if not hits:
            # Under hover, edge antialiasing can change while the complete
            # high-contrast glyph cores remain exact. Similarity alone never
            # authorizes an identity match.
            strong, level = _strong_ink(source, light)
            if strong.sum() >= 12:
                proposals = {(x, y) for _, x, y in _matches(masks[0], shape, area, True)}
                for mask in _masks(str(path), stat.st_mtime_ns, stat.st_size, light, level):
                    proposals.update((x, y) for _, x, y in _matches(mask, strong, area, False))
                for x, y in proposals:
                    region = screen[y:y + h, x:x + w]
                    local_strong, _ = _strong_ink(region, light)
                    local, _ = ink(region)
                    if np.array_equal(strong, local_strong) and (
                        np.count_nonzero(local & shape) >= 0.92 * np.count_nonzero(local | shape)
                    ):
                        hits.append((1.0, x, y))
    if approximate:
        hits.extend(_matches(masks[0], shape, area, True))
        if not hits:
            hits.extend(_matches(masks[1], shape, area, True))
    selected = []
    for hit in sorted(set(hits), reverse=True):
        _, x, y = hit
        if not any(abs(x - px) < max(3, shape.shape[1] // 3)
                   and abs(y - py) < max(3, shape.shape[0] // 2) for _, px, py in selected):
            selected.append(hit)
    return selected


def find(path, sample, box, *, roi=None, approximate=False, expand=True):
    hits = matches(path, sample, box, roi=roi)
    if not hits and roi is not None and expand:
        hits = matches(path, sample, box)
    if not hits and approximate:
        hits = matches(path, sample, box, roi=roi, approximate=True)
        if not hits and roi is not None and expand:
            hits = matches(path, sample, box, approximate=True)
    if not hits or (len(hits) > 1 and hits[0][0] - hits[1][0] < 0.10):
        return None
    return hits[0][1:]


def _runs(mask, *, gap=0):
    import numpy as np

    positions = np.flatnonzero(mask)
    if not len(positions):
        return []
    groups = np.split(positions, np.where(np.diff(positions) > gap + 1)[0] + 1)
    return [(int(group[0]), int(group[-1]) + 1) for group in groups]


def _content_x_bounds(gray):
    """Trim solid left/right sidebars whose column medians differ from the main canvas."""
    import numpy as np

    h, w = gray.shape
    if w < 400 or h < 200:
        return 0, w
    sample = gray[h // 5:(4 * h) // 5, :]
    col_med = np.median(sample, axis=0).astype(np.float32)
    main_bg = float(np.median(col_med))
    diff = np.abs(col_med - main_bg) >= 30
    runs = _runs(diff, gap=1)
    x0, x1 = 0, w
    if runs and runs[0][0] <= 6 and 40 <= runs[0][1] - runs[0][0] <= int(w * 0.4):
        x0 = runs[0][1]
    if runs and runs[-1][1] >= w - 6 and 40 <= runs[-1][1] - runs[-1][0] <= int(w * 0.4) and runs[-1][0] > x0:
        x1 = runs[-1][0]
    return (x0, x1) if x1 - x0 >= 100 else (0, w)


def _strip_tall_vertical_runs(mask, max_height=48):
    """Remove contiguous vertical strokes (table/card borders, scrollbars) taller than text/buttons."""
    import numpy as np

    padded = np.zeros((mask.shape[0] + 2, mask.shape[1]), dtype=bool)
    padded[1:-1] = mask
    diff = np.diff(padded.astype(np.int8), axis=0)
    sy, sx = np.nonzero(diff == 1)
    ey, ex = np.nonzero(diff == -1)
    if not len(sy):
        return mask
    si = np.lexsort((sy, sx))
    ei = np.lexsort((ey, ex))
    sy, sx = sy[si], sx[si]
    ey, ex = ey[ei], ex[ei]
    tall = (ey - sy) >= max_height
    if not np.any(tall):
        return mask
    out = mask.copy()
    for y0, y1, x in zip(sy[tall], ey[tall], sx[tall]):
        out[y0:y1, x] = False
    return out


def _strip_thin_horizontal_rules(mask, min_width=120, max_thickness=4):
    """Remove wide thin horizontal dividers while keeping taller filled buttons/banners."""
    import numpy as np

    padded = np.zeros((mask.shape[0], mask.shape[1] + 2), dtype=bool)
    padded[:, 1:-1] = mask
    diff = np.diff(padded.astype(np.int8), axis=1)
    sy, sx = np.nonzero(diff == 1)
    ey, ex = np.nonzero(diff == -1)
    if not len(sx):
        return mask
    wide_runs = (ex - sx) >= min_width
    if not np.any(wide_runs):
        return mask
    wide = np.zeros_like(mask, dtype=bool)
    for y, x0, x1 in zip(sy[wide_runs], sx[wide_runs], ex[wide_runs]):
        wide[y, x0:x1] = True
    vp = np.zeros((wide.shape[0] + 2, wide.shape[1]), dtype=bool)
    vp[1:-1] = wide
    vdiff = np.diff(vp.astype(np.int8), axis=0)
    vsy, vsx = np.nonzero(vdiff == 1)
    vey, vex = np.nonzero(vdiff == -1)
    si = np.lexsort((vsy, vsx))
    ei = np.lexsort((vey, vex))
    vsy, vsx = vsy[si], vsx[si]
    vey, vex = vey[ei], vex[ei]
    thin = (vey - vsy) <= max_thickness
    if not np.any(thin):
        return mask
    out = mask.copy()
    for y0, y1, x in zip(vsy[thin], vey[thin], vsx[thin]):
        out[y0:y1, x] = False
    return out


@lru_cache(maxsize=32)
def _detect_layout_cached(path, modified, size, listing, links_key):
    """Group text into bands and fields; separate links and filled-control labels."""
    import numpy as np

    gray = _pixels(path, modified, size)
    height, width = gray.shape
    x0_bound, x1_bound = _content_x_bounds(gray)
    content_w = max(1, x1_bound - x0_bound)
    # A row-wise background model tolerates zebra rows, dark chrome, and thin borders.
    step = max(1, min(4, content_w))
    bg = np.median(gray[:, x0_bound:x1_bound:step], axis=1).astype(np.int16)
    canvas_bg = int(np.median(bg[height // 10:max(height // 10 + 1, (9 * height) // 10)]))
    # A wide horizontal table/card border shifts row_bg itself; restore canvas_bg on thin rule rows
    # so both vertical border crossings and horizontal rules stay contiguous before filtering.
    for rtop, rbot in _runs(np.abs(bg - canvas_bg) >= 24, gap=0):
        if rbot - rtop <= 4:
            bg[rtop:rbot] = canvas_bg
    fg = np.zeros_like(gray, dtype=bool)
    fg[:, x0_bound:x1_bound] = np.abs(gray[:, x0_bound:x1_bound].astype(np.int16) - bg[:, None]) >= 44
    clean_fg = (
        _strip_tall_vertical_runs(fg, max_height=48)
        & _strip_thin_horizontal_rules(fg, min_width=120, max_thickness=4)
    )
    density = clean_fg.sum(axis=1)
    active = (density >= 4) & (density < content_w * 0.72)
    rows, fields = {}, {}
    for top, bottom in _runs(active, gap=1):
        if not 5 <= bottom - top <= 56:
            continue
        spans = _runs(clean_fg[top:bottom].any(axis=0), gap=max(4, (bottom - top) // 2))
        boxes = []
        for left, right in spans:
            if not 6 <= right - left <= width * 0.65:
                continue
            block = clean_fg[top:bottom, left:right]
            local_y = np.flatnonzero(block.any(axis=1))
            if len(local_y) < 5:
                continue
            boxes.append([max(0, left - 2), max(0, top + int(local_y[0]) - 2),
                          min(width, right + 2), min(height, top + int(local_y[-1]) + 3)])
        if listing and len(boxes) >= 2:
            rows[f"R{len(rows) + 1}"] = {f"C{i}": tuple(box) for i, box in enumerate(boxes, 1)}
        if not listing:
            for box in boxes:
                x0, y0, x1, y1 = box
                inner = gray[y0:y1, x0:x1]
                filled = abs(float(np.median(inner)) - float(bg[(y0 + y1) // 2])) >= 48
                fields[f"{'B' if filled else 'F'}{len(fields) + 1}"] = tuple(box)
    if not listing:
        for box in links_key:
            if not any(abs(box[0] - b[0]) < 8 and abs(box[1] - b[1]) < 8 for b in fields.values()):
                fields[f"L{len(fields) + 1}"] = tuple(box)
    return rows if listing else fields


def detect_layout(path, *, listing=False, links=()):
    """Group text into bands and fields; separate links and filled-control labels."""
    stat = Path(path).stat()
    links_key = tuple(tuple(box) for box in links)
    cached = _detect_layout_cached(str(path), stat.st_mtime_ns, stat.st_size, bool(listing), links_key)
    if listing:
        return {row_id: {col: list(box) for col, box in cols.items()} for row_id, cols in cached.items()}
    return {field_id: list(box) for field_id, box in cached.items()}


def _box_iou(a, b):
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
    if not inter:
        return 0.0
    area_a = max(1, (a[2] - a[0]) * (a[3] - a[1]))
    area_b = max(1, (b[2] - b[0]) * (b[3] - b[1]))
    return inter / float(area_a + area_b - inter)


def detect_form_controls(path, *, max_controls=30):
    """Detect interactive buttons, inputs, and selects (K1..Kn) from a desktop screenshot."""
    import numpy as np

    gray = pixels(path)
    height, width = gray.shape
    x0_b, x1_b = _content_x_bounds(gray)
    content_w = max(1, x1_b - x0_b)
    candidates = []

    # Source A: filled colored buttons from layout detector (B*).
    layout = detect_layout(path, listing=False)
    for key, box in layout.items():
        if not key.startswith("B"):
            continue
        bw, bh = box[2] - box[0], box[3] - box[1]
        if 24 <= bw <= 460 and 16 <= bh <= 56:
            candidates.append([int(box[0]), int(box[1]), int(box[2]), int(box[3])])

    # Source B: bordered rectangular <input>, <select>, and native gray <button> controls.
    step = max(1, min(4, content_w))
    bg = np.median(gray[:, x0_b:x1_b:step], axis=1).astype(np.int16)
    canvas_bg = int(np.median(bg[height // 10:max(height // 10 + 1, (9 * height) // 10)]))
    for rtop, rbot in _runs(np.abs(bg - canvas_bg) >= 24, gap=0):
        if rbot - rtop <= 4:
            bg[rtop:rbot] = canvas_bg
    border = np.abs(gray.astype(np.int16) - bg[:, None]) >= 28

    horiz_by_y = {}
    for y in range(height):
        segs = [
            (x0_b + l, x0_b + r)
            for l, r in _runs(border[y, x0_b:x1_b], gap=0)
            if 36 <= r - l <= 520
        ]
        if segs:
            horiz_by_y[y] = segs

    for y_top, top_segs in sorted(horiz_by_y.items()):
        for x_l, x_r in top_segs:
            for y_bot in range(y_top + 18, min(height, y_top + 53)):
                bot_segs = horiz_by_y.get(y_bot)
                if not bot_segs:
                    continue
                matched = False
                for bx_l, bx_r in bot_segs:
                    if abs(bx_l - x_l) > 4 or abs(bx_r - x_r) > 4:
                        continue
                    xl = max(0, min(x_l, bx_l))
                    xr = min(width, max(x_r, bx_r))
                    left_cov = border[y_top:y_bot + 1, max(0, xl - 1):min(width, xl + 3)].any(axis=1).mean()
                    right_cov = border[y_top:y_bot + 1, max(0, xr - 3):min(width, xr + 1)].any(axis=1).mean()
                    if left_cov >= 0.70 and right_cov >= 0.70:
                        inner = gray[y_top + 2:max(y_top + 3, y_bot - 1), xl + 2:max(xl + 3, xr - 2)]
                        # Accept filled native controls (#efefef) or mostly clean bordered inputs/selects.
                        is_filled_ctrl = abs(float(np.median(inner)) - float(bg[(y_top + y_bot) // 2])) >= 14
                        ink_ratio = float((np.abs(inner.astype(np.int16) - bg[(y_top + y_bot) // 2]) >= 40).mean())
                        if is_filled_ctrl or ink_ratio < 0.35:
                            candidates.append([int(xl), int(y_top), int(xr), int(y_bot)])
                            matched = True
                            break
                if matched:
                    break

    # Deduplicate overlapping boxes (prefer tighter boxes), sort top-to-bottom then left-to-right.
    candidates.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))
    deduped = []
    for box in candidates:
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if any(
            _box_iou(box, prev) > 0.45
            or (prev[0] <= cx <= prev[2] and prev[1] <= cy <= prev[3])
            for prev in deduped
        ):
            continue
        deduped.append(box)
    deduped.sort(key=lambda b: (b[1] // 14, b[0]))
    return {f"K{i}": box for i, box in enumerate(deduped[:max_controls], 1)}


def annotate(path, output, layout, *, listing=False):
    from PIL import Image, ImageDraw

    with Image.open(path) as source:
        image = source.convert("RGB")
    draw = ImageDraw.Draw(image)
    for tag, value in layout.items():
        entries = value.items() if listing else [(tag, value)]
        for col, box in entries:
            label = f"{tag}:{col}" if listing else col
            x, y, right, bottom = box
            draw.rectangle(box, outline="#de5400")
            draw.text((x, max(0, y - 13)), label, fill="#a73400", stroke_width=1, stroke_fill="white")
    image.save(output)
    return str(output)


def _glyph(mask):
    import numpy as np
    from PIL import Image

    ys, xs = np.nonzero(mask)
    if not len(xs):
        return None
    cropped = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    # Preserve aspect independently of template normalization to font size.
    normalized = Image.fromarray((cropped * 255).astype(np.uint8)).resize((18, 28), Image.Resampling.BILINEAR)
    return np.asarray(normalized, dtype=np.float32) / 255, cropped.shape[1] / cropped.shape[0]


@lru_cache(maxsize=1)
def _digits():
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont

    fonts = [ImageFont.load_default(size=n) for n in (10, 12, 15, 19, 24)]
    for name in ("LiberationSans-Regular.ttf", "LiberationSans-Bold.ttf", "DejaVuSans.ttf",
                 "DejaVuSans-Bold.ttf", "NotoSans-Regular.ttf", "LiberationSerif-Regular.ttf",
                 "Arial.ttf", "Tahoma.ttf"):
        for size in (12, 15, 18, 22, 30):
            try:
                fonts.append(ImageFont.truetype(name, size))
            except OSError:
                break
    chars = "0123456789.,₫đdVNDvnd"
    samples = {ch: [] for ch in chars}
    for font in fonts:
        for ch in samples:
            # Missing glyphs (tofu) must not be learned as currency.
            if font.getmask(ch).getbbox() is None:
                continue
            im = Image.new("L", (54, 48))
            ImageDraw.Draw(im).text((4, 2), ch, font=font, fill=255)
            for threshold in (65, 105, 150, 195):
                shape = _glyph(np.asarray(im) > threshold)
                if shape:
                    samples[ch].append(shape)
    return {ch: (np.stack([s[0] for s in entries]), np.array([s[1] for s in entries]))
            for ch, entries in samples.items() if entries}


def _read_digits(mask, parse_amount):
    import numpy as np

    if mask[0].any() or mask[-1].any() or mask[:, 0].any() or mask[:, -1].any():
        return None
    spans = _runs(mask.any(axis=0))
    if not 1 <= len(spans) <= 23:
        return None
    heights = [np.count_nonzero(mask[:, left:right].any(axis=1)) for left, right in spans]
    typical = float(np.percentile(heights, 75))
    chars = []
    for idx, (left, right) in enumerate(spans):
        if idx and left - spans[idx - 1][1] >= typical * 0.44:
            chars.append(" ")
        sub = mask[:, left:right]
        value, ratio = _glyph(sub)
        scores = []
        for ch, (patterns, ratios) in _digits().items():
            if ch in ".," and heights[idx] > typical * 0.62:
                continue
            if ch.isdigit() and heights[idx] < typical * 0.68:
                continue
            error = np.abs(patterns - value).mean(axis=(1, 2)) + 0.24 * np.abs(np.log(ratios / ratio))
            scores.append((float(error.min()), ch))
        scores.sort()
        if len(scores) < 2:
            return None
        score, ch = scores[0]
        next_score = next((s for s, c in scores[1:] if c.casefold() != ch.casefold()), 1.0)
        if ch in ".,":
            next_score = next((s for s, c in scores[1:] if c not in ".,"), 1.0)
        if score > 0.16 or next_score - score < (0.026 if ch.isdigit() else 0.014):
            return None
        chars.append(ch)
    text = "".join(chars).strip()
    try:
        return parse_amount(text)
    except ValueError:
        return None


def read_amount(path, box, parse_amount):
    """Read complete integer text using local rendered digit templates; abstain on ambiguity."""
    import numpy as np

    gray = crop(path, box)
    mask, light = ink(gray)
    bg = np.median(np.concatenate((gray[0], gray[-1], gray[:, 0], gray[:, -1])))
    delta = (gray.astype(np.int16) - bg) * (1 if light else -1)
    values = {_read_digits(bits, parse_amount) for bits in (mask, delta > 145, delta > 190)}
    values.discard(None)
    return values.pop() if len(values) == 1 else None


def amount_crop(path, box, output):
    from PIL import Image

    gray = crop(path, box)
    image = Image.fromarray(gray)
    image.resize((image.width * 4, image.height * 4), Image.Resampling.LANCZOS).save(output)
    return str(output)


def text_crop(path, box, output):
    """Save an unlabelled 4x zoomed crop of a status or reason field."""
    return amount_crop(path, box, output)


@lru_cache(maxsize=1)
def _candidate_fonts():
    from PIL import ImageFont

    fonts = [ImageFont.load_default()]
    for size in (10, 12, 14, 16, 18, 22):
        fonts.append(ImageFont.load_default(size=size))
    for name in (
        "LiberationSans-Regular.ttf",
        "LiberationSans-Bold.ttf",
        "DejaVuSans.ttf",
        "DejaVuSans-Bold.ttf",
        "NotoSans-Regular.ttf",
        "Arial.ttf",
        "Tahoma.ttf",
    ):
        for size in (11, 13, 15, 18, 22):
            try:
                fonts.append(ImageFont.truetype(name, size))
            except OSError:
                break
    return tuple(fonts)


def _normalize_text_mask(mask, size=(160, 28)):
    import numpy as np
    from PIL import Image

    ys, xs = np.nonzero(mask)
    if len(xs) < 4:
        return None
    cropped = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = cropped.shape
    if h < 3 or w < 3:
        return None
    resized = Image.fromarray((cropped * 255).astype(np.uint8)).resize(size, Image.Resampling.BILINEAR)
    return np.asarray(resized, dtype=np.float32) / 255.0, float(w) / float(h)


def _font_supports_text(font, text):
    for ch in set(text):
        if ch.isspace():
            continue
        bbox = font.getmask(ch).getbbox()
        if bbox is None:
            return False
    return True


@lru_cache(maxsize=256)
def _render_text_templates(text):
    import numpy as np
    from PIL import Image, ImageDraw

    if not text or not str(text).strip():
        return None
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    patterns = []
    ratios = []
    for font in _candidate_fonts():
        if not _font_supports_text(font, text):
            continue
        bbox = probe.textbbox((4, 4), text, font=font)
        width = max(16, bbox[2] + 8)
        height = max(16, bbox[3] + 8)
        im = Image.new("L", (width, height), 0)
        ImageDraw.Draw(im).text((4, 4), text, font=font, fill=255)
        arr = np.asarray(im)
        for threshold in (85, 145):
            norm = _normalize_text_mask(arr >= threshold)
            if norm is None:
                continue
            pat, ratio = norm
            if any(abs(r - ratio) <= 0.03 and float(np.abs(p - pat).mean()) < 0.025
                   for p, r in zip(patterns, ratios)):
                continue
            patterns.append(pat)
            ratios.append(ratio)
    if not patterns:
        return None
    return np.stack(patterns), np.asarray(ratios, dtype=np.float32)


def _score_against_templates(obs_pat, obs_ratio, patterns, ratios):
    import numpy as np

    full_l1 = np.abs(patterns - obs_pat).mean(axis=(1, 2))
    # Split width into 4 strips so close codes differing only at the end get penalized.
    obs_slices = obs_pat.reshape(obs_pat.shape[0], 4, obs_pat.shape[1] // 4)
    tpl_slices = patterns.reshape(patterns.shape[0], patterns.shape[1], 4, patterns.shape[2] // 4)
    slice_l1 = np.abs(tpl_slices - obs_slices).mean(axis=(1, 3)).max(axis=1)
    ratio_err = np.abs(np.log(np.maximum(ratios, 1e-4) / max(obs_ratio, 1e-4)))
    combined = 0.55 * full_l1 + 0.45 * slice_l1 + 0.35 * ratio_err
    best_idx = int(np.argmin(combined))
    obs_bin = obs_pat >= 0.45
    tpl_bin = patterns[best_idx] >= 0.45
    union = int(np.count_nonzero(obs_bin | tpl_bin))
    iou = float(np.count_nonzero(obs_bin & tpl_bin)) / union if union else 0.0
    return float(combined[best_idx]), iou


def score_expected_candidate(path, box, candidate_strings):
    """Score how strongly ``box`` matches or contradicts a specific set of strings."""
    gray = crop(path, box)
    mask, _ = ink(gray)
    if int(mask.sum()) < 10:
        return {"error": 1.0, "iou": 0.0, "matched": False, "contradicted": False}
    norm = _normalize_text_mask(mask)
    if norm is None:
        return {"error": 1.0, "iou": 0.0, "matched": False, "contradicted": False}
    obs_pat, obs_ratio = norm
    best = None
    for text in candidate_strings:
        rendered = _render_text_templates(text)
        if rendered is None:
            continue
        err, iou = _score_against_templates(obs_pat, obs_ratio, *rendered)
        if best is None or err < best[0]:
            best = (err, iou)
    if best is None:
        return {"error": 1.0, "iou": 0.0, "matched": False, "contradicted": False}
    err, iou = best
    return {
        "error": round(err, 4),
        "iou": round(iou, 4),
        "matched": err <= 0.20 and iou >= 0.52,
        "contradicted": err >= 0.25 or iou < 0.38,
    }


def match_text_candidates(
    path,
    box,
    candidate_map,
    *,
    reject_templates=(),
    learned_templates=None,
    max_error=0.17,
    strong_reject_error=0.25,
    min_margin=0.03,
):
    """Classify a raw screenshot text box against a finite candidate map.

    Returns a dict with ``status`` in ``{"matched", "unknown", "uncertain"}``.
    Never force-matches out-of-set strings: if the best candidate exceeds
    ``strong_reject_error`` or has IoU < 0.38, returns ``status="unknown"``.
    """
    import numpy as np

    gray = crop(path, box)
    mask, _ = ink(gray)
    if int(mask.sum()) < 10:
        return {"status": "uncertain", "value": None, "reason": "empty_or_unusable", "source": "uncertain"}

    for label, sample_path, sample_box in reject_templates:
        if not sample_path or not sample_box:
            continue
        best_sim = max(
            similarity(path, sample_path, sample_box,
                       (box[0] - sample_box[0]) + dx, (box[1] - sample_box[1]) + dy)
            for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1))
        )
        if best_sim >= 0.78:
            return {
                "status": "matched",
                "value": label,
                "confidence": round(float(best_sim), 4),
                "margin": 1.0,
                "source": "live_anchor",
            }

    norm = _normalize_text_mask(mask)
    if norm is None:
        return {"status": "uncertain", "value": None, "reason": "empty_or_unusable", "source": "uncertain"}
    obs_pat, obs_ratio = norm

    ranked = []
    for label, texts in candidate_map.items():
        best_err = None
        best_iou = 0.0
        for text in texts:
            rendered = _render_text_templates(text)
            if rendered is None:
                continue
            err, iou = _score_against_templates(obs_pat, obs_ratio, *rendered)
            if best_err is None or err < best_err:
                best_err, best_iou = err, iou
        if learned_templates and label in learned_templates:
            for sample_path, sample_box in learned_templates[label]:
                try:
                    t_mask, _ = template(sample_path, sample_box)
                    t_norm = _normalize_text_mask(t_mask)
                except ValueError:
                    t_norm = None
                if t_norm is None:
                    continue
                t_pat, t_ratio = t_norm
                err, iou = _score_against_templates(
                    obs_pat, obs_ratio,
                    np.expand_dims(t_pat, 0), np.asarray([t_ratio], dtype=np.float32),
                )
                if best_err is None or err < best_err:
                    best_err, best_iou = err, iou
        if best_err is not None:
            ranked.append((best_err, -best_iou, label, best_iou))

    if not ranked:
        return {"status": "uncertain", "value": None, "reason": "no_templates", "source": "uncertain"}

    ranked.sort()
    best_err, _, best_label, best_iou = ranked[0]
    second_err = ranked[1][0] if len(ranked) > 1 else None
    margin = (second_err - best_err) if second_err is not None else 1.0

    if best_err >= strong_reject_error or best_iou < 0.38:
        return {
            "status": "unknown",
            "value": None,
            "best_candidate": best_label,
            "error": round(best_err, 4),
            "iou": round(best_iou, 4),
            "margin": round(second_err - best_err if second_err is not None else 0.0, 4),
            "source": "visual_templates",
        }
    if best_err <= max_error and best_iou >= 0.52 and (second_err is None or margin >= min_margin):
        return {
            "status": "matched",
            "value": best_label,
            "error": round(best_err, 4),
            "iou": round(best_iou, 4),
            "margin": round(margin, 4),
            "source": "visual_templates",
        }
    return {
        "status": "uncertain",
        "value": None,
        "best_candidate": best_label,
        "error": round(best_err, 4),
        "iou": round(best_iou, 4),
        "margin": round(second_err - best_err if second_err is not None else 0.0, 4),
        "source": "uncertain",
    }
