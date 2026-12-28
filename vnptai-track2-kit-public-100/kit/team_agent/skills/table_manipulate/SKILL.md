---
name: table_manipulate
description: Extract, clean, join, aggregate, and verify tabular data using CSV and pandas.
---

# Table manipulation

Use this workflow when the task requires analysis of rows or tables. Follow the task's
source, authentication, interaction, and output restrictions; never use hidden answers.

1. Identify the required fields, business rules, keys, date basis, filters, and output
   format. Inspect the actual source and its headers before choosing a transformation.
2. For static HTML, use `inspect_html` first. List tables with `section=tables`, then
   use `section=rows` with the observed `table_index` and an absolute `output_path` to
   export rows as JSON. Follow actual website pagination and relevant detail links;
   preview `offset` and `count` do not fetch other website pages. Inspect other file
   formats with the appropriate tools. Use another method when static HTML is insufficient
   or the task requires visual interaction.
   For code-based analysis, use `tools.inspect_html(**kwargs)` inside `execute`;
   it has the same arguments and preview limits as the tool. Export full rows to a
   new absolute `output_path`, load the resulting JSON dictionary, and use `items`.
   The export includes header rows and does not fetch other website pages. For example,
   after identifying the actual URL and table index:

   ```python
   import json
   import tempfile
   from pathlib import Path

   with tempfile.TemporaryDirectory() as folder:
       output = str(Path(folder) / 'rows.json')
       summary = tools.inspect_html(path='/tmp/orders.html', section='rows',
                                    table_index=0, output_path=output)
       with open(output, encoding='utf-8') as f:
           data = json.load(f)
   rows = data['items']
   if summary['exported_count'] != data['total'] or len(rows) != data['total']:
       raise ValueError('Incomplete export')
   if not rows or not rows[0]['cells'] or not all(c['header'] for c in rows[0]['cells']):
       raise ValueError('Inspect the source: the first row is not a usable header')
   headers = [c['text'] for c in rows[0]['cells']]
   if any(not h for h in headers) or len(set(headers)) != len(headers):
       raise ValueError('Inspect empty or duplicate headers')
   for row in rows:
       if len(row['cells']) != len(headers) or any(c['rowspan'] != '1' or c['colspan'] != '1' for c in row['cells']):
           raise ValueError('Inspect missing or merged cells')
   records = [[c['text'] for c in row['cells']] for row in rows[1:]]
   print({'rows': len(records), 'columns': headers})
   ```

   Keep links separately if needed for detail pages. Check that the rows cover all
   relevant website pages; a successful conversion does not prove data completeness.
3. For related questions, load each shared source once and compute all feasible answers in
   one `execute` batch, following real dependencies and preserving intermediate evidence.
   Process the exported JSON directly, convert it to a pandas DataFrame, or export CSV
   when useful. Preserve source headers, identifiers as strings, Unicode, and the
   information needed for joins. Inspect the JSON shape and the cells' text and links.
   Handle header rows and duplicate column names explicitly. Keep raw exports for audit.
   Confirm row counts, pagination, spans, missing cells, and any truncation before relying
   on the data; a preview or a filtered export is not necessarily the whole dataset.
4. Use pandas to process the rows when appropriate and available. Check availability first;
   install it only if task rules, network access and environment permit. Otherwise use
   Python's standard `csv` module. Parse dates explicitly; preserve IDs and leading
   zeroes. Normalize locale-specific currency carefully and use integer minor units or
   Decimal for money. Apply the actual task rules, including status, date, channel,
   cutoff, refunds, and tie-breaks when relevant; do not assume them.
5. Check join keys and cardinality to avoid duplicated or missing records. Compare
   counts and totals against the source, inspect edge cases and ties, and verify that
   every relevant page or detail record was included. Read back the requested output
   and compare it with all task requirements. Use scripts for calculations, not as a
   substitute for verifying the completeness and correctness of extracted data.
