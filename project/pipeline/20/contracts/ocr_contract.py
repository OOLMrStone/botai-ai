"""Task-local OCR policy for common/contracts/ocr_contract.py.

STEP_TYPES is the sole allowed set of step types for this task.
FIGURE_VALIDATOR selects local tagged enum cases; None means no structured cases.
Unsupported drawings remain [рисунок] in lines with figure=null.
"""

TASK_NUMBER = 20
STEP_TYPES = (
    'condition',  # запись условия
    'example',  # пример
    'proof',  # доказательство
    'estimate',  # оценка
    'computation',  # вычисление
    'answer',  # ответ
    'other',  # другое
)
FIGURE_VALIDATOR = None
