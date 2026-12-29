---
name: batch_processing
description: Process repeated read-only detail pages or files in Python with local checkpoints.
---

Inspect one example for schema. Derive distinct URLs or paths from the actual
source in code. Do not transcribe rows, IDs or prices from a preview. Use one
execute call to loop, filter, aggregate and validate. Follow task restrictions.
For authorized same-origin GETs use the actual page URL and a list of links:

    pages, failed = tools.batch_html(page_url=origin, hrefs=links, cookie_file=cookie, cache="details")
    for url, meta in pages.items():
        rows = tools.extract_snapshot(path=meta["output_path"], ref=meta["tables"][0]["ref"])
        # apply rules and aggregate locally
    print(len(pages), len(failed), list(failed.values())[:3])

Cache is optional. Reuse its name to resume missing reads on unchanged data.
Use a new cache after mutations or login changes. Check coverage, pagination,
HTTP status and page shape. For text pages read the saved JSON's content.
Do not print HTML, cookies, rows or entire datasets. Print counts, computed
answers and concise checks. Use tools.checkpoint("progress", data) after a
verified chunk and tools.restore("progress") to resume. Save requested outputs
as soon as valid, read them back and verify. Never replay side effects on retry.
