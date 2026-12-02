"""Validated tracker contract and a single, rate-limited HTTP boundary."""
import json
import math
import time
from http.client import HTTPException
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_BASE_URL = 'https://tracker.wb.ru'
BOARD_CODE = 'BOARD-4126'
REQUEST_TIMEOUT_SECONDS = 30
MAX_REQUESTS_PER_SECOND = 5
READ_MAX_ATTEMPTS = 3
EXCLUDED_STATUS_NAMES = frozenset(s.casefold() for s in ('DONE', 'ОТМЕНЕННАЯ', 'УДАЛЕННЫЕ'))


class TrackerError(Exception):
    """Safe user-facing error; never contains server bodies or transport details."""


class FatalError(TrackerError):
    pass


class IssueError(TrackerError):
    pass


class AccessDenied(TrackerError):
    pass


class Uncertain(TrackerError):
    pass


@dataclass(frozen=True)
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


@dataclass(frozen=True)
class Sprint:
    id: str
    name: str
    dates: str = ''


@dataclass(frozen=True)
class Issue:
    code: str
    name: str
    status: str

    @property
    def excluded(self) -> bool:
        return self.status.strip().casefold() in EXCLUDED_STATUS_NAMES


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        # Never forward a Basic credential to an unexpected host.
        return None


def http_request(method: str, url: str, headers: Dict[str, str],
                 body: Optional[bytes], timeout: int) -> Response:
    request = Request(url, data=body, headers=headers, method=method)
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            return Response(response.status, dict(response.headers.items()), response.read())
    except HTTPError as error:
        try:
            return Response(error.code, dict(error.headers.items()), b'')
        finally:
            error.close()


def text_field(obj: Any, key: str) -> str:
    if not isinstance(obj, dict) or not isinstance(obj.get(key), str) or not obj[key].strip():
        raise FatalError('Неожиданный формат ответа API: отсутствует поле ' + key + '.')
    return obj[key]


class Client:
    def __init__(self, token: str, transport: Callable[..., Response] = http_request,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
            raise FatalError('Токен должен содержать значение после Basic без пробелов и переносов строк.')
        self._token = token
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._next_request = 0.0

    def _wait(self) -> None:
        delay = self._next_request - self._clock()
        if delay > 0:
            self._sleep(delay)
        # Slightly more than 200 ms avoids six starts on a one-second boundary.
        self._next_request = self._clock() + 1.0 / MAX_REQUESTS_PER_SECOND + 0.001

    def _retry_delay(self, headers: Mapping[str, str], attempt: int) -> None:
        raw = next((v for k, v in headers.items() if k.lower() == 'retry-after'), '')
        delay = float(2 ** attempt)
        if raw:
            try:
                seconds = float(raw)
            except ValueError:
                try:
                    seconds = (parsedate_to_datetime(raw) - datetime.now(timezone.utc)).total_seconds()
                except (ValueError, TypeError, OverflowError):
                    seconds = delay
            if not math.isfinite(seconds) or seconds > 60:
                raise FatalError('Сервер просит длительное ожидание. Повторите запуск позже.')
            delay = max(delay, seconds)
        self._sleep(delay)

    def request(self, method: str, path: str, payload: Optional[Dict[str, Any]] = None) -> Any:
        reading = method == 'GET'
        for attempt in range(READ_MAX_ATTEMPTS if reading else 1):
            self._wait()
            try:
                response = self._transport(method, API_BASE_URL + '/public-api/v1' + path,
                                           {'Authorization': 'Basic ' + self._token,
                                            'Content-Type': 'application/json'},
                                           None if payload is None else json.dumps(payload).encode('utf-8'),
                                           REQUEST_TIMEOUT_SECONDS)
            except (OSError, URLError, HTTPException):
                if not reading:
                    raise Uncertain('Ответ на перенос потерян.') from None
                if attempt + 1 == READ_MAX_ATTEMPTS:
                    raise FatalError('Трекер недоступен после трёх попыток чтения.') from None
                self._retry_delay({}, attempt)
                continue
            if response.status == 401:
                raise FatalError('Авторизация отклонена. Замените сохранённый токен.')
            if response.status == 403:
                raise AccessDenied('Доступ запрещён (HTTP 403).')
            if response.status == 429 or response.status >= 500:
                if reading:
                    if attempt + 1 == READ_MAX_ATTEMPTS:
                        raise FatalError('Трекер недоступен или ограничил частоту запросов.')
                    self._retry_delay(response.headers, attempt)
                    continue
                if response.status == 429:
                    raise FatalError('Сервер ограничил частоту запросов. Выполнение остановлено.')
                raise Uncertain('Сервер не подтвердил результат переноса.')
            if not 200 <= response.status < 300:
                if not reading and response.status in (400, 404, 409, 422):
                    raise IssueError('Перенос отклонён: HTTP ' + str(response.status) + '.')
                raise FatalError('Запрос отклонён: HTTP ' + str(response.status) + '.')
            try:
                return json.loads(response.body)
            except (ValueError, UnicodeError):
                if not reading:
                    raise Uncertain('Ответ переноса имеет неизвестный формат.') from None
                raise FatalError('Ответ API не является корректным JSON.') from None
        raise FatalError('Чтение не выполнено.')

    def sprints(self) -> List[Sprint]:
        data = self.request('GET', '/sprint/search?board_code=' + BOARD_CODE)
        if not isinstance(data, dict) or not isinstance(data.get('sprints'), list):
            raise FatalError('Неожиданный формат списка спринтов.')
        result = []
        seen = set()
        for row in data['sprints']:
            identifier, name = text_field(row, 'id'), text_field(row, 'name')
            if identifier in seen or type(row.get('archived')) is not bool:
                raise FatalError('Некорректный или повторяющийся спринт в ответе API.')
            seen.add(identifier)
            if not row['archived']:
                dates = ' — '.join(row[k] for k in ('startDate', 'endDate') if isinstance(row.get(k), str))
                result.append(Sprint(identifier, name, dates))
        return result

    def issues(self, sprint_id: str) -> List[Issue]:
        data = self.request('GET', '/sprint/' + quote(sprint_id, safe='') + '/issue')
        if not isinstance(data, dict) or data.get('boardCode') != BOARD_CODE or not isinstance(data.get('issue'), list):
            raise FatalError('Некорректная выборка задач или другая доска; перенос остановлен.')
        result = []
        seen = set()
        for row in data['issue']:
            code = text_field(row, 'id')
            if code in seen:
                raise FatalError('Повторяющийся код задачи в ответе API.')
            seen.add(code)
            result.append(Issue(code, text_field(row, 'name'), text_field(row.get('state'), 'name')))
        return result

    def move(self, code: str, source: str, target: str) -> None:
        data = self.request('POST', '/transition', {'from': source, 'to': target, 'issueCode': [code]})
        if isinstance(data, dict) and data.get('success') is True:
            return
        if isinstance(data, dict) and data.get('success') is False:
            raise IssueError('API вернул success=false.')
        raise Uncertain('API не подтвердил успех переноса.')

    def task_access_denied(self, code: str, source: str, target: str) -> bool:
        # A POST 403 alone cannot establish task-specific scope. Verify both
        # sprint reads and a denied individual issue read before continuing.
        self.issues(source)
        self.issues(target)
        try:
            self.request('GET', '/issue/' + quote(code, safe=''))
        except AccessDenied:
            return True
        return False
