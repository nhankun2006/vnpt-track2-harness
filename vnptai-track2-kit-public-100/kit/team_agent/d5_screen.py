"""Task-side graphical controls. Read pixels from the desktop API only."""
import os
from pathlib import Path



# Chromium 1280x720. Each theme has a distinct header, link column and row pitch.
THEMES = {
    (30, 41, 59): ("sidebar", 253, 313, 55),
    (20, 83, 45): ("green", 81, 313, 38),
    (255, 255, 255): ("plain", 13, 237, 24),
    (31, 59, 92): ("erp", 36, 310, 31),
}


def controls(image, tickets=False):
    if image.size != (1280, 720):
        raise ValueError("Unexpected desktop size")
    theme, left, first, pitch = THEMES[image.getpixel((5, 100))]
    if tickets and theme == "erp":
        first = 355
    links = []
    for expected in range(first, 680, pitch):
        for y in range(expected - 3, expected + 4):
            colors = [image.getpixel((x, y)) for x in range(left, left + 38)]
            if sum(b - r > 40 for r, g, b in colors) >= 27:
                links.append([left + 18, y - 6])
                break
        else:
            break
    return theme, links


def capture(actions, table=None):
    from PIL import Image
    from oracle_duyet_phieu_chi_gui import desktop
    desktop(actions)
    with Image.open(Path(os.environ["TEAM_AGENT_WORK"]) / "voucher.png") as image:
        if table == "certificate":
            # The form has a red frame even without a stamp. Only inspect the
            # interior of the signature box, below the printed address.
            left, top = {"plain": (490, 475), "erp": (510, 535)}[THEMES[image.getpixel((5, 100))][0]]
            crop = image.convert("RGB").crop((left, top, left + 200, top + 75))
            red = sum(count for count, (r, g, b) in crop.getcolors(15000)
                      if r > 140 and g < 100 and b < 100)
            return True if red > 600 else False if red < 40 else None
        if table == "filled":
            # The classic form shows only the last two lines of a long body.
            y = recipient_y(image)
            return any(max(image.getpixel((x, row))[:3]) < 100
                       for x in range(835, 964) for row in range(y - 26, y))
        if table in ("tickets", "mail"):
            return controls(image.convert("RGB"), table == "tickets")
        if table != "recipient":
            return None
        # Locate the inline compose form after sent messages shift it down.
        return recipient_y(image)


def recipient_y(image):
    for y in range(670, 390, -1):
        if sum(max(image.getpixel((x, y))[:3]) < 205 for x in range(44, 214)) > 155:
            return y - 10
    raise ValueError("Cannot find recipient input")
