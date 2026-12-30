"""Run generated Python inside the task container with task-tool helpers."""
from __future__ import annotations

import base64
from contextlib import redirect_stdout
import importlib.util
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType

from workspace import Workspace


AVAILABLE_SKILLS = (
    'table_manipulate',
    'batch_processing',
    'd5_desktop',
    'd1_cap_nhat_gia_hang_loat',
    'd1_dieu_chinh_ton_kho',
    'd1_nhap_kho_theo_giao_hang',
    'd1_duyet_phieu_chi_gui',
    'd3_don_thu_muc_chung',
    'd3_khoi_phuc_sao_luu',
    'd3_phan_tich_nhat_ky',
    'd3_ra_soat_du_lieu_ca_nhan',
    'd3_sua_cau_hinh',
)


def run(helper_path, skill_path, encoded_code, root):
    spec = importlib.util.spec_from_file_location('team_task_tools', helper_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    work = Workspace(root, module)

    def search_skill(*, name):
        if name not in AVAILABLE_SKILLS:
            raise ValueError('Skill not found. Available skills: ' + ', '.join(AVAILABLE_SKILLS))
        path = Path(skill_path)
        if name != 'table_manipulate':
            path = path.with_name(f'{name}.md') if path.name != 'SKILL.md' else path.parents[1] / name / 'SKILL.md'
        return path.read_text(encoding='utf-8')

    tools = ModuleType('tools')
    tools.inspect_html = lambda **kwargs: module.inspect_html(kwargs)
    tools.read_file = lambda **kwargs: module.read_file(kwargs)
    tools.verify_evidence = lambda **kwargs: module.verify(kwargs)
    tools.extract_snapshot = module.extract_snapshot
    tools.download_attachment = module.download_attachment
    tools.search_skill = search_skill
    for name in ('checkpoint', 'restore', 'save_script', 'read_script', 'patch_script', 'run_script', 'batch_html'):
        setattr(tools, name, getattr(work, name))
    code_dir = str(Path(__file__).resolve().parent)
    if code_dir not in sys.path:
        sys.path.insert(0, code_dir)
    if (Path(code_dir) / 'd3_tools.py').is_file():
        import d3_tools as _d3_tools
        tools.d3 = _d3_tools
    if (Path(code_dir) / 'd1_tools.py').is_file():
        import d1_tools as _d1_tools
        tools.d1 = _d1_tools
    if (Path(code_dir) / 'd1_resolvers.py').is_file():
        import d1_resolvers as _d1_resolvers
        tools.d1_resolvers = _d1_resolvers
    if (Path(code_dir) / 'd1_gui.py').is_file():
        import d1_gui as _d1_gui
        tools.d1_gui = _d1_gui
    sys.modules['tools'] = tools
    source = base64.urlsafe_b64decode(encoded_code).decode('utf-8')
    namespace = {'__name__': '__main__', 'tools': tools, 'search_skill': search_skill,
                 'inspect_html': tools.inspect_html, 'read_file': tools.read_file,
                 'verify_evidence': tools.verify_evidence}
    # Preserve the original source across subsequent inspection and patch calls.
    with tempfile.NamedTemporaryFile(mode='w+', encoding='utf-8', dir=root,
                                     suffix='.stdout', delete=False) as stream:
        try:
            with redirect_stdout(stream):
                exec(compile(source, '<execute>', 'exec'), namespace)
        except Exception:
            if not any(api in source for api in ('patch_script', 'run_script', 'read_script')):
                work._write(work._path('failed', '.py'), source)
                print('Saved source as failed. Inspect and patch it before retrying.', file=sys.stderr)
            raise
        finally:
            stream.seek(0)
            preview = stream.read(3001)
            if len(preview) > 3000:
                print(preview[:1300])
                print(f'[Preview only. Full stdout: {stream.name}. Aggregate locally and verify coverage.]')
            else:
                print(preview, end='')
                Path(stream.name).unlink()


def main():
    root = os.environ.get('TEAM_AGENT_WORK')
    if root:
        run(*sys.argv[1:4], root)
    else:
        with tempfile.TemporaryDirectory() as folder:
            run(*sys.argv[1:4], folder)


if __name__ == '__main__':
    main()
