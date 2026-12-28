"""Run generated Python inside the task container with task-tool helpers."""
from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace


def main():
    helper_path, skill_path, encoded_code = sys.argv[1:4]
    spec = importlib.util.spec_from_file_location('team_task_tools', helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def inspect_html(**kwargs):
        return module.inspect_html(kwargs)

    def inspect_document(**kwargs):
        return module.inspect_document(kwargs)

    def verify_evidence(**kwargs):
        return module.verify(kwargs)

    def search_skill(*, name):
        if name != 'table_manipulate':
            raise ValueError('Skill not found. Available skill: table_manipulate')
        return Path(skill_path).read_text(encoding='utf-8')

    source = base64.urlsafe_b64decode(encoded_code).decode('utf-8')
    namespace = {'__name__': '__main__', 'inspect_html': inspect_html,
                 'inspect_document': inspect_document, 'verify_evidence': verify_evidence,
                 'search_skill': search_skill,
                 'tools': SimpleNamespace(inspect_html=inspect_html, inspect_document=inspect_document,
                                          verify_evidence=verify_evidence,
                                          search_skill=search_skill)}
    exec(compile(source, '<execute>', 'exec'), namespace)


if __name__ == '__main__':
    main()
