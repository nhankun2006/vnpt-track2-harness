"""Install the task-side Python runtime once per Harbor environment."""
import hashlib
import json
from pathlib import Path
import shlex
import tarfile
import tempfile
import uuid

PACKAGE = Path(__file__).resolve().parent
D1_SKILLS = (
    "d1_cap_nhat_gia_hang_loat",
    "d1_dieu_chinh_ton_kho",
    "d1_nhap_kho_theo_giao_hang",
    "d1_duyet_phieu_chi_gui",
)
D3_SKILLS = (
    "d3_don_thu_muc_chung",
    "d3_khoi_phuc_sao_luu",
    "d3_phan_tich_nhat_ky",
    "d3_ra_soat_du_lieu_ca_nhan",
    "d3_sua_cau_hinh",
)
SKILLS = ("table_manipulate", "batch_processing", "d5_desktop", *D1_SKILLS, *D3_SKILLS)
IMPORTS = ("openpyxl", "numpy", "pandas", "PIL", "requests", "bs4", "pypdf")


def dependency_archive():
    lock = PACKAGE.parent / "task-requirements.txt"
    if not lock.is_file():
        return None
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()[:16]
    archive = lock.parent / ".task-runtime" / f"deps-{digest}.tar.gz"
    return archive if archive.is_file() else None


class TaskRuntime:
    def __init__(self):
        self.root = f"/tmp/team_agent_{uuid.uuid4().hex}"
        self.libraries = []
        self.bundled = False

    @property
    def prefix(self):
        return (f'export PYTHONPATH="{self.root}/deps${{PYTHONPATH:+:$PYTHONPATH}}" '
                'PYTHONDONTWRITEBYTECODE=1 PIP_NO_INDEX=1 OPENBLAS_NUM_THREADS=1; ')

    async def prepare(self, environment):
        root = self.root
        with tempfile.TemporaryDirectory() as folder:
            helpers = Path(folder) / "helpers.tar.gz"
            with tarfile.open(helpers, "w:gz") as tar:
                for filename in ("oracle_tra_danh_sach.py", "oracle_trich_cong_van.py",
                                 "code_mode.py", "task_tools.py", "workspace.py", "oracle_interviews.py",
                                 "oracle_don_hang_b2b.py",
                                 "oracle_ho_so_du_thau.py",
                                 "oracle_tra_cuu_bao_hanh.py",
                                 "d6_web.py", "d6_gui.py", "d5_web.py", "d5_screen.py", "oracle_doi_chieu_ba_ben.py",
                                 "receipt_files.py", "oracle_duyet_phieu_chi_gui.py",
                                 "document_viewer.py", "oracle_doi_chieu_nhap_kho.py",
                                 "oracle_cong_theo_thang.py", "oracle_tach_thanh_dong.py",
                                 "oracle_max_theo_nhom.py", "oracle_dien_gia_tri.py",
                                 "oracle_bang_cong_luong.py", "oracle_duyet_thanh_toan_ncc.py",
                                 "oracle_duyet_chi_quy.py", "oracle_duyet_don_nghi_phep.py", "d2_gui.py",
                                 "d1_tools.py", "d1_resolvers.py", "d1_gui.py", "d1_visual.py",
                                 "d3_tools.py", "d3_batches.py",
                                 "warehouse.py", "price_shop.py", "oracle_prices.py",
                                 "oracle_dieu_chinh_ton_kho.py",
                                 "oracle_nhap_kho_theo_giao_hang.py"):
                    tar.add(PACKAGE / filename, arcname=filename)
                for name in SKILLS:
                    tar.add(PACKAGE / "skills" / name / "SKILL.md", arcname=f"{name}.md")
            await environment.upload_file(helpers, root + ".tar.gz")
        setup = (f"mkdir -m 700 {root} && mkdir {root}/deps && "
                 f"tar xzf {root}.tar.gz -C {root} && unlink {root}.tar.gz")
        result = await environment.exec(setup, timeout_sec=20)
        if result.return_code:
            raise RuntimeError("Could not unpack Code Mode helpers in task container")
        archive = dependency_archive()
        if archive:
            await environment.upload_file(archive, f"{root}/deps.tar.gz")
            result = await environment.exec(
                f"tar xzf {root}/deps.tar.gz -C {root}/deps && unlink {root}/deps.tar.gz",
                timeout_sec=40)
            if result.return_code:
                raise RuntimeError("Could not unpack the offline task dependencies")
            self.bundled = True
        # Probe the task interpreter, which can differ from the harness interpreter.
        probe = f"""import importlib, json
available = []
for name in {IMPORTS!r}:
    try:
        importlib.import_module(name)
    except Exception:
        continue
    available.append(name)
print(json.dumps(available))"""
        result = await environment.exec(self.prefix + "python3 -P -c " + shlex.quote(probe), timeout_sec=25)
        if result.return_code == 0:
            available = json.loads(result.stdout)
            self.libraries = [name for name in IMPORTS if name in available]

    def description(self):
        libraries = ", ".join(self.libraries) or "none verified"
        return f"Verified Python imports for this task: {libraries}. Use the standard library for missing packages."
