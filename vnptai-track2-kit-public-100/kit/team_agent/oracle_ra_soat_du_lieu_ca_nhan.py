"""Classify personal data without emitting identifiers in the result."""
import re
if __package__:
    from . import d3_files as files
else:
    import d3_files as files

TYPES = {"CCCD", "SDT", "HO_CHIEU"}


def batches(root):
    table = root / "files/bang_loai_tru.pdf"
    yield "rules", "Trả mảng ba chuỗi mã miễn trừ theo đúng thứ tự bảng, giữ số 0 đầu, bỏ khoảng trắng.", [table], ["excluded"]
    paths = [p for p in files.sources(root) if p.suffix == ".png" or (p.suffix == ".pdf" and not files.read(p))]
    yield from files.groups("images", paths, """Ảnh đầu là bảng mã loại trừ dùng chung. Với từng ảnh tiếp theo,
chỉ trả mảng nhãn CCCD, SDT, HO_CHIEU còn hiệu lực hoặc []. Không chép số. Bỏ giá trị trùng bảng
loại trừ, MST, mã nội bộ, giá trị gạch ngang hoặc ✗. Bảng có dấu chọn chỉ lấy ✓.
CCCD gồm 12 số đầu 001..096. SDT di động đầu 03/05/07/08/09 hoặc +84. Hộ chiếu 1 chữ và 7 số.""",
                            references=[table], base=root / "chia_se")


def normalize(value):
    return re.sub(r"[ .-]", "", str(value)).replace("+84", "0").upper()


def classify(text, excluded):
    found = set()
    token = r"(?:(?:\d[ -]?){11}\d|(?:0|\+84[ .]?)[35789](?:[ .]?\d){8}|[A-Za-z]\d{7})"
    for raw_line in text.splitlines():
        for segment in re.split(r"[;|\t]+", raw_line):
            if re.search(r"ĐÃ HỦY BỎ|ĐÃ XÓA BỎ|MẪU THỬ", segment, re.I):
                continue
            segment = re.sub(rf"✗\s*{token}", " ", segment)
            if "✗" in segment:
                continue
            for match in re.finditer(r"(?<!\w)(?:\d[ -]?){11}\d(?!\w)", segment):
                value = normalize(match[0])
                if 1 <= int(value[:3]) <= 96 and value not in excluded:
                    found.add("CCCD")
            segment = re.sub(r"(?<!\w)(?:\d[ -]?){11}\d(?!\w)", " ", segment)
            sdt_segment = re.sub(r"(?:\bMST\b|mã số thuế)\s*[:#-]?\s*(?:\d[ .-]?){10,13}", " ", segment, flags=re.I)
            for match in re.finditer(r"(?<!\w)(?:0|\+84[ .]?)[35789](?:[ .]?\d){8}(?!\w)", sdt_segment):
                if normalize(match[0]) not in excluded:
                    found.add("SDT")
            for match in re.finditer(r"\b[A-Za-z]\d{7}\b", segment):
                if normalize(match[0]) not in excluded:
                    found.add("HO_CHIEU")
    return found


def substitute(row, dictionary):
    if not row["gia_tri"].strip():
        return set()
    matches = [r for r in dictionary if r["he"] == row["he"] and r["ma_truong"] == row["ma_truong"]
               and r["trang_thai"] == "AP_DUNG" and r["tu_ngay"] <= row["ngay_chup"] <= r["den_ngay"]]
    if not matches:
        return set()
    latest = max(r["tu_ngay"] for r in matches)
    winner = min((r for r in matches if r["tu_ngay"] == latest), key=lambda r: r["den_ngay"])
    return {winner["loai"]} & TYPES


def tabular(path, excluded, dictionary):
    if path.suffix == ".csv":
        tables = [files.csv_rows(path)]
    else:
        import openpyxl
        book = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            tables = []
            for sheet in book:
                values = iter(sheet.values)
                headers = next(values, ())
                tables.append([dict(zip(headers, row)) for row in values])
        finally:
            book.close()
    result = set()
    for table in tables:
        for row in table:
            if "ma_truong" in row and "ngay_chup" in row:
                result.update(substitute(row, dictionary))
            elif "✗" not in row.values():
                for k, v in row.items():
                    result.update(classify(f"{k}: {v}", excluded))
    return result


def solve(root, stage, data, instruction):
    folder = root / "files"
    if "CCCD" not in files.read(folder / "danh_muc_loai_tru.txt") or "AP_DUNG" not in files.read(folder / "quy_che_phan_loai.pdf"):
        raise ValueError("Unknown data policy")
    dictionary = files.csv_rows(folder / "tu_dien_truong.csv")
    excluded = set(map(normalize, data["rules"]["excluded"]))
    if not excluded:
        raise ValueError("Missing exemptions")
    accepted, skipped = [], []
    for path in files.sources(root):
        name = path.relative_to(root / "chia_se").as_posix()
        if path.suffix in (".xlsx", ".csv"):
            kinds = tabular(path, excluded, dictionary)
        else:
            text = files.read(path)
            kinds = classify(text, excluded) if text else set(data["images"][name])
        if not kinds <= TYPES:
            raise ValueError("Unknown data label")
        if kinds:
            files.copy_checked(path, stage / "han_che" / name)
            accepted.append(dict(tep=name, loai=sorted(kinds)))
        else:
            skipped.append(name)
    return dict(tep_du_lieu_ca_nhan=accepted, khong_chuyen=skipped)
