"""Shared task-side document readers and staged output for D3."""
import csv
import hashlib
import importlib
import json
import os
from pathlib import Path
import shutil
import tempfile
from xml.etree import ElementTree
from zipfile import ZipFile

FAMILIES = ("don-thu-muc-chung", "khoi-phuc-sao-luu", "phan-tich-nhat-ky",
            "ra-soat-du-lieu-ca-nhan", "sua-cau-hinh")


def module_name(family):
    if family.removeprefix("d3.") not in FAMILIES:
        raise ValueError("Unknown D3 family")
    return "oracle_" + family[3:].replace("-", "_")


def csv_rows(path, delimiter=","):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, delimiter=delimiter))


def read(path):
    if path.suffix == ".pdf":
        from pypdf import PdfReader
        return "\n".join(p.extract_text() for p in PdfReader(path).pages).strip()
    if path.suffix == ".docx":
        with ZipFile(path) as doc:
            root = ElementTree.fromstring(doc.read("word/document.xml"))
        return "\n".join("".join(t.text or "" for t in p.findall(".//{*}t")) for p in root.iter()
                         if p.tag.endswith("}p"))
    if path.suffix == ".png":
        return ""
    return path.read_text(encoding="utf-8-sig")


def sources(root):
    return [p for p in sorted((root / "chia_se").rglob("*")) if p.is_file() and not p.is_symlink()]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_checked(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)
    if digest(src) != digest(dest):
        raise IOError("Copy verification failed")


MAX_SHEET_DIM = 4096


def scan(path):
    import math
    from PIL import Image
    if path.suffix == ".png":
        return Image.open(path).convert("RGB")
    from pypdf import PdfReader
    pages = [image.image.convert("RGB") for p in PdfReader(path).pages for image in p.images]
    if not pages:
        raise ValueError("No scanned pages")
    cols = 1 if len(pages) == 1 else math.ceil(math.sqrt(len(pages)))
    rows = math.ceil(len(pages) / cols)
    cell_w = max(p.width for p in pages)
    cell_h = max(p.height for p in pages)
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white")
    for idx, page in enumerate(pages):
        r, c = divmod(idx, cols)
        sheet.paste(page, (c * cell_w, r * cell_h))
    longest = max(sheet.width, sheet.height)
    if longest > MAX_SHEET_DIM:
        scale = MAX_SHEET_DIM / longest
        sheet = sheet.resize((max(1, round(sheet.width * scale)), max(1, round(sheet.height * scale))),
                             Image.Resampling.LANCZOS)
    return sheet


def groups(label, paths, prompt, size=5, references=(), base=None):
    chunk = max(1, size - len(references))
    for start in range(0, len(paths), chunk):
        part = paths[start:start+chunk]
        keys = [p.relative_to(base).as_posix() if base is not None else p.name for p in part]
        yield label, prompt, list(references) + part, keys


def prepare(module, root, work):
    batches, cache = [], {}
    for label, prompt, paths, keys in module.batches(root):
        images = []
        for path in paths:
            if path not in cache:
                filename = f"scan-{len(cache)}.png"
                scan(path).save(work / filename)
                cache[path] = filename
            images.append(cache[path])
        names = [p.relative_to(root).as_posix() if root in p.parents else p.name for p in paths]
        batches.append(dict(label=label, prompt=prompt, images=images,
                            names=names, keys=keys))
    (work / "manifest.json").write_text(json.dumps(batches, ensure_ascii=False))


def publish(module, root, data, instruction, work):
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)
        answer = module.solve(root, stage, data, instruction)
        (stage / "answer.json").write_text(json.dumps(answer, ensure_ascii=False, indent=2))
        output = root / "output"
        output.mkdir(exist_ok=True)
        for path in stage.rglob("*"):
            if path.is_file():
                dest = output / path.relative_to(stage)
                if output.resolve() not in dest.resolve().parents:
                    raise ValueError("Unexpected output path")
                copy_checked(path, dest)


def run(family, instruction=None):
    module = importlib.import_module(module_name(family))
    work = Path(os.environ["TEAM_AGENT_WORK"])
    if instruction is None:
        prepare(module, Path("/app"), work)
    else:
        publish(module, Path("/app"), json.loads((work / "facts.json").read_text()), instruction, work)
    print("D3 complete")
