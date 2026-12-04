"""Task-local OCR policy for common/contracts/ocr_contract.py.

STEP_TYPES is the sole allowed set of step types for this task.
FIGURE_VALIDATOR selects local tagged enum cases; None means no structured cases.
Unsupported drawings remain [рисунок] in lines with figure=null.
"""

TASK_NUMBER = 16
STEP_TYPES = (
    'condition',  # запись условия
    'odz',  # ОДЗ
    'substitution',  # замена
    'transform',  # преобразование
    'solve',  # решение простейшего уравнения или неравенства
    'intervals',  # метод интервалов
    'back_substitution',  # обратная замена
    'selection',  # отбор: корни на отрезке, учёт ОДЗ
    'answer',  # ответ
    'other',  # другое
)
FIGURE_VALIDATOR = 'pipeline/{task_number}/helpers/validation/figures.py'
