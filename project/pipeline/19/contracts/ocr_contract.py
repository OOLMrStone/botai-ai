"""Task-local OCR policy for common/contracts/ocr_contract.py.

STEP_TYPES is the sole allowed set of step types for this task.
FIGURE_VALIDATOR selects local tagged enum cases; None means no structured cases.
Unsupported drawings remain [рисунок] in lines with figure=null.
"""

TASK_NUMBER = 19
STEP_TYPES = (
    'condition',  # запись условия
    'odz',  # ОДЗ
    'substitution',  # замена
    'transform',  # преобразование
    'model',  # модель: сведение задачи к уравнению, неравенству или системе
    'construction',  # рисунок, построение, график
    'critical',  # критические значения параметра
    'cases',  # исследование случаев, число решений
    'answer',  # ответ
    'other',  # другое
)
FIGURE_VALIDATOR = None
