"""Exact repository paths, bound task selection and per-run sequential capabilities."""
import hashlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
READ_ORDER=(
    'pipeline/common/prompts/main.md','pipeline/common/prompts/ocr.md',
    'pipeline/{task_number}/prompts/ocr_specialties.md','pipeline/{task_number}/contracts/ocr_contract.py',
    'pipeline/common/prompts/analysis.md','statement.md','solution.md',
    'pipeline/{task_number}/prompts/analysis_specialties.md','pipeline/common/contracts/analysis_contract.py',
    'ocr_result.json','pipeline/common/prompts/grading.md',
    'pipeline/{task_number}/prompts/criteria.md','pipeline/common/contracts/result_contract.py','analysis_result.json')
OUTPUTS=('ocr_result.json','analysis_result.json','result.json')
READER_PATH='pipeline/common/prompts/reading.md'
READING_CONTRACT='pipeline/common/contracts/reading_contract.py'
LAYOUT_PATH='pipeline/common/prompts/layout.md'
OCR_FILES=(READER_PATH,READING_CONTRACT,LAYOUT_PATH)
EGE_STATUS_PATH='pipeline/{task_number}/prompts/ege_status.md'


def instruction(name, *, root=ROOT):
    """Read one standalone-stage instruction at its canonical active path."""
    if name not in {'preparation.md','expert_grading.md','expert_tex_repair.md'}:
        raise AccessDenied('Not a standalone-stage instruction')
    path=Path(root)/'pipeline'/'common'/'prompts'/name
    if any(parent.is_symlink() for parent in (path,*path.parents)):
        raise AccessDenied('Symlink repository paths are not allowed')
    return path.read_text(encoding='utf-8')


def read_order(number):
    if number in (15,18):
        index=READ_ORDER.index('pipeline/common/contracts/analysis_contract.py')
        return (*READ_ORDER[:index],EGE_STATUS_PATH,*READ_ORDER[index:])
    return READ_ORDER


class AccessDenied(ValueError):
    pass


class RepositoryFiles:
    def __init__(self,number,root=ROOT):
        self.root=Path(root).resolve();self.number=number
        self.read_order=read_order(number)
        self.hashes={path:self._digest(self._bytes(path)) for path in self.read_order if path.startswith('pipeline/')}
        self.hashes.update({path:self._digest(self._bytes(path)) for path in OCR_FILES})

    @staticmethod
    def _digest(raw):return hashlib.sha256(raw).hexdigest()

    def _bytes(self,logical):
        if logical not in (*self.read_order,*OCR_FILES) or not logical.startswith('pipeline/'):
            raise AccessDenied('File is not an allowed repository path')
        relative=Path(logical.replace('{task_number}',str(self.number)))
        current=self.root
        for part in relative.parts:
            current=current/part
            if current.is_symlink():raise AccessDenied('Symlink repository paths are not allowed')
        if not current.is_file() or not current.resolve().is_relative_to(self.root):
            raise AccessDenied('Allowed file is missing or outside the repository')
        return current.read_bytes()

    def read(self,logical):
        raw=self._bytes(logical)
        if self._digest(raw)!=self.hashes[logical]:
            raise AccessDenied('Repository file changed during this run')
        return raw.decode('utf-8')

    def assert_unchanged(self):
        for path in self.hashes:self.read(path)

    def validate(self,logical,value,context):
        return self.contract_call(logical,'validate',value,context)

    def contract_call(self,logical,entry,value,context):
        # Only allowlisted, hash-pinned repository code is executable; never a model artifact.
        if not logical.endswith('_contract.py') or entry not in {'validate','validate_response','assemble_response','validate_reading'}:
            raise AccessDenied('Not a contract entry')
        namespace={'__name__':'botai_contract','__file__':logical}
        exec(compile(self.read(logical),logical,'exec'),namespace)
        return namespace[entry](value,context)
