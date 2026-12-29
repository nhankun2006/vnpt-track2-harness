"""Capture pages through the visible Xem chứng từ controls in the task."""
from pathlib import Path
import time


def capture(folder, fields):
    from PIL import Image
    from oracle_doi_chieu_nhap_kho import _click, _cmd, _layout

    toolbar, _, _ = _layout(fields, locate_save=True)

    def screenshot(box):
        return _cmd("import", "-window", "root", "-crop", box, "-depth", "8", "rgb:-")

    def indicator():
        return screenshot(f"90x22+130+{toolbar - 11}")

    def turn(x):
        before = indicator()
        _click(x, toolbar)
        for _ in range(5):
            if indicator() != before:
                return True
            time.sleep(.1)
        return False

    # Return to the beginning even if the viewer was left on another page.
    for _ in range(12):
        if not turn(55):
            break
    else:
        raise ValueError("cannot find first page")

    # Skip the fixed caret in the left margin.
    width, height = 774, toolbar - 20
    box = f"{width}x{height}+20+0"
    for number in range(1, 13):
        # Page up/down using the scrollbar track, not the focused form.
        for _ in range(4):
            top = screenshot(box)
            _click(1273, 15)
            if screenshot(box) == top:
                break
        else:
            raise ValueError("cannot find top of document")
        parts = [Image.frombytes("RGB", (width, height), top)]
        for _ in range(5):
            _click(1273, 780)
            part = Image.frombytes("RGB", (width, height), screenshot(box))
            if part.tobytes() == parts[-1].tobytes():
                break
            parts.append(part)
        else:
            raise ValueError("cannot find bottom of document")
        page = stitch(parts)
        page.save(Path(folder) / f"page-{number}.png")
        if not turn(285):
            print("Viewer pages", number)
            return
    raise ValueError("too many pages")


def stitch(parts):
    """Join the regions at their longest exact overlap, retaining both if uncertain."""
    from PIL import Image
    width, height = parts[0].size
    result = Image.new("RGB", (width, height * len(parts)))
    end = 0
    previous = None
    for part in parts:
        rows = part.tobytes()
        overlap = 0
        if previous:
            stride = width * 3
            for n in range(height - 1, 9, -1):
                if previous[-n * stride:] == rows[:n * stride]:
                    overlap = n
                    break
        result.paste(part, (0, end - overlap))
        end += height - overlap
        previous = rows
    return result.crop((0, 0, width, end))
