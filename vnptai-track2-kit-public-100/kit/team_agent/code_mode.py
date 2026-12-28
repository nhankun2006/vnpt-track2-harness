"""Run generated Python inside the task container with task-tool helpers."""
from __future__ import annotations

import base64
import importlib.util
import json
import sys
import tempfile
from pathlib import Path


def main():
    helper_path, encoded_code = sys.argv[1:3]
    spec = importlib.util.spec_from_file_location('team_task_tools', helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def inspect_html(**kwargs):
        return module.inspect_html(kwargs)

    def inspect_document(**kwargs):
        return module.inspect_document(kwargs)

    def verify_evidence(**kwargs):
        return module.verify(kwargs)

    def table_rows(**kwargs):
        """Return all matching rows from one static page without preview limits."""
        if any(key in kwargs for key in ('section', 'output_path', 'offset', 'count')):
            raise ValueError('table_rows controls section, output_path, offset and count')
        with tempfile.TemporaryDirectory(prefix='team-code-table-') as folder:
            path = Path(folder) / 'rows.json'
            summary = module.inspect_html({**kwargs, 'section': 'rows', 'output_path': str(path)})
            data = json.loads(path.read_text(encoding='utf-8'))
            if summary['exported_count'] != data['total'] or len(data['items']) != data['total']:
                raise ValueError('table export count does not match')
            return data

    source = base64.urlsafe_b64decode(encoded_code).decode('utf-8')
    namespace = {'__name__': '__main__', 'inspect_html': inspect_html,
                 'inspect_document': inspect_document, 'verify_evidence': verify_evidence,
                 'table_rows': table_rows}
    exec(compile(source, '<execute_code>', 'exec'), namespace)


if __name__ == '__main__':
    main()
