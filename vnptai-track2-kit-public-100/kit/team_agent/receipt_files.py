"""Task-side image discovery and verified, atomic CSV/XLSX export."""
import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory


def discover(directory, previews=None):
    paths = sorted(str(p) for p in Path(directory).iterdir()
                   if p.suffix.lower() in {".jpg", ".jpeg", ".png"} and not p.is_symlink() and p.is_file())
    if previews and len(paths) <= 12:
        from PIL import Image, ImageOps
        for i, path in enumerate(paths, 1):
            with Image.open(path) as image:
                w, h = image.size
                if 1.35 <= w / h <= 1.6:
                    # Landscape cash form. Enlarge the handwritten body, excluding the margins.
                    box = (int(.05*w), int(.16*h), int(.96*w), int(.84*h))
                    image = ImageOps.autocontrast(image.crop(box).resize((1600, 820)))
                image.save(Path(previews) / f"voucher-{i}.png")
                # An independent reading should not be biased by the numeric amount.
                if 1.35 <= w / h <= 1.6:
                    image.paste("white", (100, 488, 510, 578))
                    image = image.crop((0, 465, 1600, 700))
                image.save(Path(previews) / f"words-{i}.png")
    print(json.dumps(paths))


def export(output, sheet, table):
    target = Path(output)
    with TemporaryDirectory(dir=target.parent) as folder:
        path = Path(folder) / target.name
        if sheet:
            from openpyxl import Workbook, load_workbook
            book = Workbook()
            book.active.title = sheet
            for row in table:
                book.active.append(row)
            book.save(path)
            check = load_workbook(path, data_only=True)
            actual = [list(row) for row in check.active.values]
            check.close()
            if check.sheetnames != [sheet] or actual != table:
                raise ValueError("workbook verification failed")
        else:
            with path.open("w", encoding="utf-8", newline="") as stream:
                csv.writer(stream).writerows(table)
            with path.open(encoding="utf-8", newline="") as stream:
                if list(csv.reader(stream)) != [list(map(str, row)) for row in table]:
                    raise ValueError("CSV verification failed")
        path.replace(target)
    print("Receipts verified", len(table) - 1)
