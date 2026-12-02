"""Interactive preview and transfer of a frozen source-sprint selection."""
from dataclasses import dataclass
from typing import Callable, List
from .api import AccessDenied, Client, FatalError, Issue, IssueError, Sprint, TrackerError, Uncertain


@dataclass(frozen=True)
class Outcome:
    issue: Issue
    category: str
    reason: str


def select_sprint(sprints: List[Sprint], prompt: str, read: Callable[[str], str],
                  write: Callable[[str], None], other: str = '') -> Sprint:
    while True:
        try:
            index = int(read(prompt)) - 1
        except ValueError:
            write('Введите номер спринта из списка.')
            continue
        if not 0 <= index < len(sprints):
            write('Введите номер спринта из списка.')
        elif sprints[index].id == other:
            write('Целевой спринт должен отличаться от исходного.')
        else:
            return sprints[index]


def report(outcomes: List[Outcome], write: Callable[[str], None]) -> None:
    write('\nИтог:')
    categories = ('Перенесена', 'Пропущена', 'Ошибка', 'Неизвестно', 'Не обработана')
    for result in outcomes:
        write('{} | {} | {} | {}: {}'.format(result.issue.code, result.issue.name,
                                             result.issue.status, result.category, result.reason))
    write('; '.join('{}: {}'.format(c, sum(o.category == c for o in outcomes)) for c in categories))


def transfer(client: Client, tasks: List[Issue], source: str, target: str,
             outcomes: List[Outcome], write: Callable[[str], None]) -> None:
    for index, task in enumerate(tasks):
        posted = False
        uncertain = False
        try:
            current = next((t for t in client.issues(source) if t.code == task.code), None)
            if current is None:
                outcomes.append(Outcome(task, 'Пропущена', 'Уже отсутствует в исходном спринте.'))
                continue
            if current.excluded:
                outcomes.append(Outcome(current, 'Пропущена', 'Изменился статус: ' + current.status))
                continue
            posted = True
            try:
                client.move(task.code, source, target)
            except Uncertain:
                uncertain = True
                # A write is never retried. Both reads use the same limiter.
                in_source = any(t.code == task.code for t in client.issues(source))
                in_target = any(t.code == task.code for t in client.issues(target))
                if in_target and not in_source:
                    outcomes.append(Outcome(current, 'Перенесена', 'Перенос проверен по двум спринтам (проверено).'))
                else:
                    outcomes.append(Outcome(current, 'Неизвестно',
                                            'После проверки: исходный={}, целевой={}; запрос не повторялся.'.format(
                                                'да' if in_source else 'нет', 'да' if in_target else 'нет')))
            else:
                outcomes.append(Outcome(current, 'Перенесена', 'API подтвердил успех.'))
        except IssueError as error:
            outcomes.append(Outcome(task, 'Ошибка', str(error)))
        except AccessDenied:
            try:
                task_denied = posted and not uncertain and client.task_access_denied(task.code, source, target)
            except (TrackerError, EOFError, KeyboardInterrupt):
                task_denied = False
            if task_denied:
                outcomes.append(Outcome(task, 'Ошибка', 'Нет доступа к этой задаче.'))
                continue
            outcomes.append(Outcome(task, 'Неизвестно' if uncertain else 'Ошибка',
                                    'Общий отказ доступа; выполнение остановлено.'))
            outcomes.extend(Outcome(t, 'Не обработана', 'Остановка из-за отказа доступа.') for t in tasks[index + 1:])
            break
        except (TrackerError, EOFError, KeyboardInterrupt) as error:
            reason = str(error) if isinstance(error, TrackerError) else 'Выполнение прервано пользователем.'
            outcomes.append(Outcome(task, 'Неизвестно' if uncertain or (posted and not isinstance(error, TrackerError)) else 'Ошибка', reason))
            outcomes.extend(Outcome(t, 'Не обработана', 'Выполнение остановлено.') for t in tasks[index + 1:])
            break


def run(client: Client, read: Callable[[str], str] = input,
        write: Callable[[str], None] = print) -> int:
    try:
        sprints = client.sprints()
        if len(sprints) < 2:
            write('Для доски BOARD-4126 доступно менее двух активных спринтов. Перенос невозможен.')
            return 1
        write('Активные спринты BOARD-4126:')
        for number, sprint in enumerate(sprints, 1):
            write('{}. {} {}'.format(number, sprint.name, sprint.dates))
        source = select_sprint(sprints, 'Номер исходного спринта: ', read, write)
        target = select_sprint(sprints, 'Номер целевого спринта: ', read, write, source.id)
        initial = client.issues(source.id)
        tasks = [task for task in initial if not task.excluded]
        outcomes = [Outcome(t, 'Пропущена', 'Исключённый статус: ' + t.status) for t in initial if t.excluded]
        write('\nПредпросмотр: {} → {}'.format(source.name, target.name))
        write('К переносу ({}):'.format(len(tasks)))
        for task in tasks:
            write('{} | {} | {}'.format(task.code, task.name, task.status))
        write('Пропущено ({}):'.format(len(outcomes)))
        for skipped in outcomes:
            write('{} | {} | {} | {}'.format(skipped.issue.code, skipped.issue.name,
                                              skipped.issue.status, skipped.reason))
        if not tasks:
            write('Нет задач для переноса. Изменений нет.')
            return 0
        answer = read('Для переноса введите «да» (любой другой ответ отменяет): ')
        if answer.strip().casefold() != 'да':
            write('Перенос отменён. Изменений нет.')
            return 0
    except (EOFError, KeyboardInterrupt):
        write('\nВвод прерван. Изменений нет.')
        return 0
    except TrackerError as error:
        write('Выполнение остановлено: ' + str(error))
        return 1
    transfer(client, tasks, source.id, target.id, outcomes, write)
    report(outcomes, write)
    return int(any(o.category in ('Ошибка', 'Неизвестно', 'Не обработана') for o in outcomes))
