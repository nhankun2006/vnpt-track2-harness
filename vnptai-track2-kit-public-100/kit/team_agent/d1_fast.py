"""Deterministic fast path for the D1 web families, ahead of the agentic D1 flow.

Temporary: see FAST_PATH_O1.md. Set TEAM_D1_FAST=0 to disable.
run() returns False only when nothing was written, so the caller may fall back.
"""
import json
import os

from team_agent import oracle_dieu_chinh_ton_kho as stocktake
from team_agent import oracle_nhap_kho_theo_giao_hang as deliveries
from team_agent import oracle_prices

PRICES = "d1.cap-nhat-gia-hang-loat"
FAMILIES = {PRICES, "d1.dieu-chinh-ton-kho", "d1.nhap-kho-theo-giao-hang"}


def enabled():
    return os.environ.get("TEAM_D1_FAST", "1") != "0"


async def run(family, instruction, libraries, tool, read_images):
    """tool(name, args) -> (result, image); read_images(prompt, images, max_tokens) -> text."""
    if not {"requests", "bs4", "pypdf"}.issubset(libraries):
        return False
    if family == PRICES:
        return await _prices(instruction, tool, read_images)
    if family == "d1.dieu-chinh-ton-kho":
        spec = stocktake.inputs(instruction)
        if not spec:
            return False
        paths = [spec[-1]] if spec[-1].endswith(".png") else []
        return await _warehouse(stocktake, paths, instruction, tool, read_images)
    if family == "d1.nhap-kho-theo-giao-hang":
        spec = deliveries.inputs(instruction)
        if not spec:
            return False
        count, scanned = spec
        paths = [f"/app/files/phieu_giao/phieu_giao_{i:02}.png"
                 for i in range(1, count + 1)] if scanned else []
        return await _warehouse(deliveries, paths, instruction, tool, read_images)
    return False


async def _images(paths, tool):
    images = []
    for path in paths:
        _, image = await tool("view_image", {"path": path})
        if not image:
            return None
        images.append(image)
    return images


async def _prices(instruction, tool, read_images):
    task = oracle_prices.recognize(instruction)
    if not task:
        return False
    transcription = ""
    if task.notice and task.notice.endswith(".png"):
        images = await _images([task.notice], tool)
        if not images:
            return False
        transcription = await read_images(oracle_prices.VISION_PROMPT, images, 2048) or ""
    code = f"from oracle_prices import run\nrun({instruction!r}, {transcription!r})"
    if len(code) > 12000:
        return False
    result, _ = await tool("execute", {"code": code})
    if result.startswith("exit_code: 0\nstdout:\nPricing preflight declined:"):
        return False
    if not result.startswith("exit_code: 0\nstdout:\nPrices verified:"):
        # A save may have completed even when the response was lost.
        raise RuntimeError("Unconfirmed price update. Check the catalog before retrying.")
    return True


async def _warehouse(module, paths, instruction, tool, read_images):
    vision = {}
    if paths:
        images = await _images(paths, tool)
        if not images:
            return False
        text = await read_images(module.PROMPT, images, 3072) or ""
        try:
            vision, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
        except ValueError:
            return False
    name = module.__name__.split(".")[-1]
    code = f"import warehouse, {name}\nwarehouse.run({name}, {instruction!r}, {vision!r})"
    if len(code) > 12000:
        return False
    result, _ = await tool("execute", {"code": code})
    if result.startswith("exit_code: 0\nstdout:\nWarehouse preflight declined:"):
        return False
    if not result.startswith("exit_code: 0\nstdout:\nWarehouse verified"):
        raise RuntimeError("Unconfirmed warehouse update. Inspect documents before retrying.")
    return True
