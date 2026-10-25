"""Exact repository paths, bound task selection and per-run sequential capabilities."""
import hashlib
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
READ_ORDER=(
    'tasks/common/prompts/main.md','tasks/common/prompts/ocr.md',
    'tasks/{task_number}/prompts/ocr_specialties.md','tasks/{task_number}/contracts/ocr_contract.py',
    'tasks/common/prompts/analysis.md','statement.md','solution.md',
    'tasks/{task_number}/prompts/analysis_specialties.md','tasks/common/contracts/analysis_contract.py',
    'ocr_result.json','tasks/common/prompts/grading.md',
    'tasks/{task_number}/prompts/criteria.md','tasks/common/contracts/result_contract.py','analysis_result.json')
STAGE_ENDS=(4,10,14)
OUTPUTS=('ocr_result.json','analysis_result.json','result.json')


class AccessDenied(ValueError):
    pass


class RepositoryFiles:
    def __init__(self,number,root=ROOT):
        self.root=Path(root).resolve();self.number=number
        self.hashes={path:self._digest(self._bytes(path)) for path in READ_ORDER if path.startswith('tasks/')}

    @staticmethod
    def _digest(raw):return hashlib.sha256(raw).hexdigest()

    def _bytes(self,logical):
        if logical not in READ_ORDER or not logical.startswith('tasks/'):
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
        # Only allowlisted, hash-pinned repository code is executable; never a model artifact.
        if not logical.endswith('_contract.py'):raise AccessDenied('Not a contract')
        namespace={'__name__':'botai_contract','__file__':logical}
        exec(compile(self.read(logical),logical,'exec'),namespace)
        return namespace['validate'](value,context)
