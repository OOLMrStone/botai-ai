"""Task-local OCR policy for common/contracts/ocr_contract.py.

STEP_TYPES is the sole allowed set of step types for this task.
FIGURE_VALIDATOR selects local tagged enum cases; None means no structured cases.
Unsupported drawings remain [рисунок] in lines with figure=null.
"""

TASK_NUMBER = 17
STEP_TYPES = (
    'condition',  # запись условия
    'model',  # модель: сведение задачи к уравнению, неравенству или системе
    'transform',  # преобразование
    'computation',  # вычисление
    'solve',  # решение простейшего уравнения или неравенства
    'answer',  # ответ
    'other',  # другое
)
FIGURE_VALIDATOR = None
