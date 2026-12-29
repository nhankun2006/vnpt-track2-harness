"""Reconcile the two documents visible in Xem chứng từ."""
import json
import os
from pathlib import Path
import re
import subprocess
import unicodedata


def recognize(instruction):
    text = " ".join(unicodedata.normalize("NFC", instruction).lower().split())
    required = ("đối chiếu chứng từ nhập kho", "xem chứng từ", "display=:99", "1280x800",
                "chỉ thanh toán theo **số lượng nhận đạt**", "đơn giá và thuế gtgt ghi trên hóa đơn",
                "tính thuế trên tổng tiền hàng thực nhận, làm tròn xuống đồng",
                "có đúng một mặt hàng", "lưu đáp án")
    if not all(part in text for part in required):
        return None
    if re.findall(r"trường '([^']+)'", text) != [
        "tên mặt hàng nhận thiếu", "số lượng nhận thiếu", "số tiền phải thanh toán (đã gồm thuế gtgt)"
    ]:
        return None
    pages = re.search(r"hóa đơn của nhà cung cấp \(trang 1\)(, phiếu giao hàng \(trang 2\))?"
                      r" và biên bản kiểm nhận của thủ kho \(trang ([23])\)", text)
    if pages and int(pages[2]) == 2 + bool(pages[1]):
        return int(pages[2])


VISION_PROMPT = """Chép nguyên dữ liệu từ hai ảnh theo thứ tự hóa đơn GTGT và biên bản kiểm nhận.
Chỉ trả JSON dạng {"invoice":"số hóa đơn","reference":"theo hóa đơn số trên biên bản",
"vat":8,"subtotal":0,"billed":[["mã","tên hàng",số lượng,đơn giá,thành tiền]],
"accepted":[["mã","tên hàng",số lượng nhận đạt]]}.
Giữ số 0 đầu mã và số hóa đơn. Nếu không có cột mã hàng, dùng "" cho mã ở cả hai bảng.
Chép đủ mọi dòng, đúng dấu tiếng Việt, không ghép ĐVT vào tên. Nếu tên bị đè bởi ĐVT,
đọc tên đầy đủ từ biên bản. vat là phần trăm thực tế, subtotal là Cộng tiền hàng trước thuế.
Mọi số tiền và số lượng là số nguyên không dấu phân cách. Không tính đáp án.
Nếu không đọc rõ hoặc sai loại chứng từ trả {}."""


def solve(content):
    data = json.loads(content.strip().removeprefix("```json").removesuffix("```"))
    if not isinstance(data["invoice"], str) or not data["invoice"].strip() or data["invoice"] != data["reference"]:
        raise ValueError("Different invoices")

    def index(rows):
        if not isinstance(rows, list):
            raise ValueError("Expected a list of items")
        result = {}
        for code, name, *values in rows:
            if not isinstance(code, str) or not isinstance(name, str) or not name.isprintable():
                raise ValueError("Invalid item")
            key = (bool(code), unicodedata.normalize("NFC", code or name).strip().casefold())
            if not key[1] or not name.strip() or key in result:
                raise ValueError("Ambiguous item")
            if any(type(v) is not int or v < 0 for v in values):
                raise ValueError("Invalid quantity or price")
            result[key] = (name.strip(), *values)
        return result

    billed, accepted = index(data["billed"]), index(data["accepted"])
    vat = data["vat"]
    if billed.keys() != accepted.keys() or type(vat) is not int or not 0 <= vat <= 100:
        raise ValueError("Check items and VAT")
    subtotal = payable = 0
    missing = []
    for key, (name, qty, price, amount) in billed.items():
        _, received = accepted[key]
        if received > qty or qty * price != amount or not price or not qty:
            raise ValueError("Inconsistent invoice or receipt")
        subtotal += amount
        payable += received * price
        if received < qty:
            missing.append((name, qty - received))
    if len(missing) != 1 or subtotal != data["subtotal"]:
        raise ValueError("Check invoice total or shortage")
    name, shortage = missing[0]
    return name, str(shortage), str(payable + payable * vat // 100)


def _cmd(*args, **kwargs):
    return subprocess.run(args, env=dict(os.environ, DISPLAY=":99"), check=True,
                          timeout=5, stdout=subprocess.PIPE, **kwargs).stdout


def _layout(count=3, locate_save=False):
    # The toolbar can be above or below the form. Locate the white left
    # edge of Next and the white entry interiors in the lower panel.
    title = _cmd("xdotool", "search", "--onlyvisible", "--name", ".", "getwindowname", "%@")
    pixels = _cmd("import", "-window", "root", "-depth", "8", "gray:-")
    if title.decode().strip() != "Xem chứng từ" or len(pixels) != 1280 * 800:
        raise ValueError("Unexpected desktop")

    def centers(x, height):
        column = pixels[510 * 1280 + x::1280]
        return [510 + m.start() + height // 2 for m in re.finditer(b"\xff+", column)
                if len(m[0]) == height]

    toolbar, = centers(238, 29)
    fields = centers(1230, 19)
    if len(fields) != count or any(b - a != 29 for a, b in zip(fields, fields[1:])):
        raise ValueError("Unexpected form")
    if locate_save:
        start = (fields[-1] + 24) * 1280
        button, = [m.start() + 53 for m in re.finditer(b"\xff+", pixels[start:start + 1280])
                   if len(m[0]) == 107]
        return toolbar, fields, button
    return toolbar, fields


def _click(x, y):
    _cmd("xdotool", "mousemove", str(x), str(y), "click", "1", "sleep", "0.15")


def capture(page, folder):
    toolbar, _ = _layout()
    for _ in range(page - 1):
        _click(55, toolbar)
    for number in range(1, page + 1):
        if number > 1:
            _click(285, toolbar)
        if number in (1, page):
            _cmd("import", "-window", "root", "-crop", "794x554+0+0",
                 str(Path(folder) / f"document-{number}.png"))
    print("Captured documents")


def save(answer):
    _, fields, button = _layout(len(answer), locate_save=True)
    for y, value in zip(fields, answer, strict=True):
        _click(1120, y)
        _cmd("xdotool", "key", "End", "shift+Home", "BackSpace")
        # xclip owns the clipboard in a background process until replaced.
        subprocess.run(["xclip", "-selection", "clipboard"], input=value.encode(),
                       env=dict(os.environ, DISPLAY=":99"), check=True, timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _cmd("xdotool", "key", "ctrl+v", "sleep", "0.1")

    def verify():
        for y, expected in zip(fields, answer, strict=True):
            _click(1120, y)
            _cmd("xdotool", "key", "End", "shift+Home", "ctrl+c", "sleep", "0.1")
            if _cmd("xclip", "-selection", "clipboard", "-out").decode() != expected:
                raise RuntimeError("Unexpected field value")

    verify()
    _click(button, fields[-1] + 38)
    # A failed save may also leave entries populated. Check the
    # green acknowledgement below the button before reading the form back.
    status = _cmd("import", "-window", "root", "-crop", f"130x22+{button - 65}+{fields[-1] + 61}",
                  "-depth", "8", "rgb:-")
    if sum(g > max(r, b) + 40 for r, g, b in zip(status[::3], status[1::3], status[2::3])) < 20:
        raise RuntimeError("Missing save acknowledgement")
    verify()
    print("Receipt verified", answer)
