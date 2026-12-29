---
name: table_manipulate
description: Extract tabular data into pandas DataFrames and query, join, aggregate, and verify it in code mode.
---

# Table manipulation

Use the built-in static page reader before writing a parser. A default
`tools.inspect_html(url=..., cookie_file=...)` saves a snapshot with complete
content, links, forms and tables. Reuse its output_path across calls. In discovery
print only table indices and headers. Never print raw records. A separate explicit
section='rows' export stores its rows in data['items'].

Once columns are known, in ONE `execute` read the saved JSON, build a pandas
DataFrame and immediately query and aggregate it. If columns are known upfront,
export in that same call. Reuse the saved file and combine paginated lists before
filtering. Return computed answers and concise validation evidence.

Answer list-only questions directly. For questions needing details, union the matching
IDs across questions, fetch each unique detail once in a Python loop inside that same
execution, and reuse the results. Keep separate filters for each answer. Include any
additional IDs required by other sources such as refunds. Report missing details.
If the execution timeout requires splitting work, persist completed results and resume
only pending IDs.

Adapt this single block to the actual URL, credentials, indices, columns and rules.
This example assumes one page, one detail link per ID and a detail table with SKUs.

```python
import json
from pathlib import Path
from urllib.parse import urlsplit
import pandas as pd

source = 'https://example.test/orders'
def table(url, index, saved_path=None):
    if urlsplit(url)[:2] != urlsplit(source)[:2]:
        raise ValueError('Unexpected origin')
    if saved_path is None:
        saved_path = tools.inspect_html(url=url, cookie_file='/app/.session')['output_path']
    data = json.loads(Path(saved_path).read_text(encoding='utf-8'))['tables'][index]
    rows = data['rows']
    if not rows or len(rows) != data['row_count']:
        raise ValueError('Incomplete export')
    headers = [c['text'] for c in rows[0]['cells'] if c['header']]
    if not headers or not all(headers) or len(set(headers)) != len(headers):
        raise ValueError('Check headers')
    if any(len(r['cells']) != len(headers) or any(c['rowspan'] != '1' or
           c['colspan'] != '1' for c in r['cells']) for r in rows):
        raise ValueError('Check merged or missing cells')
    return pd.DataFrame([[c['text'] for c in r['cells']] for r in rows[1:]],
                        columns=headers, dtype='string'), rows[1:]

df, rows = table(source, 0)  # pass saved_path when already fetched
state = 'done'
selected = df.query('status == @state', engine='python')
targets = {}
for i, key in selected['ID'].items():
    link, = rows[i]['cells'][df.columns.get_loc('ID')]['links']
    if not key or not link['href'] or targets.setdefault(key, link['href']) != link['href']:
        raise ValueError('Missing or conflicting detail link')
skus = set()
for url in dict.fromkeys(targets.values()):
    lines, _ = table(url, 0)
    if lines.empty or lines['SKU'].eq('').any():
        raise ValueError('Incomplete detail')
    skus.update(lines['SKU'])
print(dict(rows=len(df), selected=len(selected), orders=len(targets), unique_skus=len(skus)))
```

Keep IDs as strings. Parse dates and money explicitly. Verify coverage, join cardinality,
cutoffs, ties and output requirements. If pandas is unavailable and cannot be installed
within task restrictions, perform the equivalent query with the standard library.
