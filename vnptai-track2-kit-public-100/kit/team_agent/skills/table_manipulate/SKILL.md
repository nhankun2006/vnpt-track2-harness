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
   For code-based analysis, `execute` injects `tools.inspect_html(**kwargs)` and
   `tools.table_rows(**kwargs)` in one Python execution; do not import them. Call
   `describe` with `name=table_rows, kind=python_api` for a working example.
   `tools.table_rows` returns all rows of
   one static page as a dictionary with `items`; each row has `cells` with `text` and
   `links`. It includes header rows and does not fetch other website pages.
3. Process the exported JSON directly, convert it to a pandas DataFrame, or export CSV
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
