---
name: table_manipulate
description: Extract tabular data into pandas DataFrames and query, join, aggregate, and verify it in code mode.
---

# Table manipulation

Use the built-in static page reader before writing a parser. A default
`tools.inspect_html(url=..., cookie_file=...)` saves a snapshot with complete
content, links, forms and tables. Reuse its output_path across calls. In discovery
print only output_path, table refs and headers. Never print raw records. A separate explicit
section='rows' export stores its rows in data['items']. For snapshots use
`tools.extract_snapshot(path=..., ref=..., fields=...)` to project columns without
re-fetching or writing a parser. Omit fields for all unique column names. Resolve
a navigation ref with the same API without fields to get the link or form dict.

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
from urllib.parse import urlsplit
import pandas as pd

source = 'https://example.test/orders'
def table(meta, index, fields):
    rows = tools.extract_snapshot(path=meta['output_path'],
        ref=meta['tables'][index]['ref'], fields=fields)
    return pd.DataFrame.from_records(rows, columns=list(fields)).astype('string')

# Reuse the previous metadata if available instead of calling inspect_html again.
meta = tools.inspect_html(url=source, cookie_file='/app/.session')
df = table(meta, 0, {'ID': 'ID', 'status': 'status',
                     'url': {'column': 'ID', 'attr': 'href'}})
state = 'done'
selected = df.query('status == @state', engine='python')
targets = selected[['ID', 'url']].drop_duplicates()
if (targets.isna().any().any() or targets.eq('').any().any()
        or targets['ID'].duplicated().any()):
    raise ValueError('Missing or conflicting detail link')
skus = set()
for url in targets['url'].unique():
    if urlsplit(url)[:2] != urlsplit(source)[:2]:
        raise ValueError('Unexpected origin')
    detail = tools.inspect_html(url=url, cookie_file='/app/.session')
    lines = table(detail, 0, {'SKU': 'SKU'})
    if lines.empty or lines['SKU'].eq('').any():
        raise ValueError('Incomplete detail')
    skus.update(lines['SKU'])
print(dict(rows=len(df), selected=len(selected), orders=len(targets), unique_skus=len(skus)))
```

Keep IDs as strings. Parse dates and money explicitly. Verify coverage, join cardinality,
cutoffs, ties and output requirements. If pandas is unavailable and cannot be installed
within task restrictions, perform the equivalent query with the standard library.
