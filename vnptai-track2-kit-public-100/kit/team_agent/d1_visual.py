"""Bounded screenshot analysis for the D1 desktop resolver."""
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=12)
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


@lru_cache(maxsize=100)
def _template(path, modified, size, box):
    shape, light = ink(crop(path, list(box)))
    if shape.sum() < 12 or shape.mean() > 0.80 or min(shape.shape) < 4 or shape.size > 28000:
        raise ValueError(f"Text box {list(box)} does not contain a usable visual anchor")
    return shape, light


def template(path, box):
    stat = Path(path).stat()
    return _template(str(path), stat.st_mtime_ns, stat.st_size, tuple(box))


@lru_cache(maxsize=10)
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
    yy, xx = np.nonzero(votes >= len(indices) - (2 if approximate else 0))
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


def detect_layout(path, *, listing=False, links=()):
    """Group text into bands and fields; separate links and filled-control labels."""
    import numpy as np

    gray = pixels(path)
    height, width = gray.shape
    # A row-wise background model tolerates zebra rows, dark chrome, and thin borders.
    bg = np.median(gray[:, :width:8], axis=1).astype(np.int16)
    fg = np.abs(gray.astype(np.int16) - bg[:, None]) >= 44
    density = fg.sum(axis=1)
    active = (density >= 4) & (density < width * 0.72)
    rows, fields = {}, {}
    for top, bottom in _runs(active, gap=1):
        if not 5 <= bottom - top <= 43:
            continue
        spans = _runs(fg[top:bottom].any(axis=0), gap=max(4, (bottom - top) // 2))
        boxes = []
        for left, right in spans:
            if not 6 <= right - left <= width * 0.65:
                continue
            block = fg[top:bottom, left:right]
            local_y = np.flatnonzero(block.any(axis=1))
            if len(local_y) < 5:
                continue
            boxes.append([max(0, left - 2), max(0, top + int(local_y[0]) - 2),
                          min(width, right + 2), min(height, top + int(local_y[-1]) + 3)])
        if listing and len(boxes) >= 2:
            rows[f"R{len(rows) + 1}"] = {f"C{i}": box for i, box in enumerate(boxes, 1)}
        if not listing:
            for box in boxes:
                x0, y0, x1, y1 = box
                inner = gray[y0:y1, x0:x1]
                filled = abs(float(np.median(inner)) - float(bg[(y0 + y1) // 2])) >= 48
                fields[f"{'B' if filled else 'F'}{len(fields) + 1}"] = box
    if not listing:
        for box in links:
            if not any(abs(box[0] - b[0]) < 8 and abs(box[1] - b[1]) < 8 for b in fields.values()):
                fields[f"L{len(fields) + 1}"] = box
    return rows if listing else fields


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
