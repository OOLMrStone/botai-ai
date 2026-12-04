"""Project task numbers and trusted score scales."""
MAX_SCORES = {14: 2, 15: 3, 16: 2, 17: 2, 18: 3, 19: 4, 20: 4}


SUPPORTED_TASKS = frozenset(MAX_SCORES)


DEFAULT_TASK = 16


TASK_TITLES = {14: 'Уравнение', 15: 'Стереометрия', 16: 'Неравенство', 17: 'Экономическая задача',
               18: 'Планиметрия', 19: 'Задача с параметром', 20: 'Числа и их свойства'}


def task_max_score(task_number: int) -> int:
    if type(task_number) is not int or task_number not in MAX_SCORES:
        raise ValueError(f'Unsupported grading task: {task_number!r}')
    return MAX_SCORES[task_number]

