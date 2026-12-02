import json
import unittest
from sprint_transfer.api import Client, Response, TrackerError


def issue(code='TASK-1', status='В работе', **extra):
    return dict(id=code, name='Название', state={'name': status}, **extra)


def listing(*items):
    return {'boardCode': 'BOARD-4126', 'issue': list(items)}


class FakeHTTP:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, body, timeout))
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result if isinstance(result, Response) else Response(200, {}, json.dumps(result).encode())


class Clock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, delay):
        self.now += delay


class PreviewTests(unittest.TestCase):
    def client(self, http):
        clock = Clock()
        return Client('fixture-token', http, clock.time, clock.sleep)

    def test_fixed_board_active_sprints_and_raw_basic(self):
        http = FakeHTTP({'sprints': [dict(id='a', name='Первый', archived=False),
                                    dict(id='b', name='Архив', archived=True)]})
        sprints = self.client(http).sprints()
        self.assertEqual([s.id for s in sprints], ['a'])
        self.assertEqual(http.calls[0][1], 'https://tracker.wb.ru/public-api/v1/sprint/search?board_code=BOARD-4126')
        self.assertEqual(http.calls[0][2]['Authorization'], 'Basic fixture-token')
        self.assertEqual(http.calls[0][4], 30)
        self.assertEqual([call[0] for call in http.calls], ['GET'])

    def test_exact_statuses_and_subtask_membership(self):
        http = FakeHTTP(listing(issue('T-1', ' done '), issue('T-2', ' отмененная '),
                                issue('T-3', ' УДАЛЕННЫЕ '), issue('T-4', 'Закрыто', isActive=False),
                                issue('SUB-1', parent='OTHER-1')))
        tasks = self.client(http).issues('a')
        self.assertEqual([t.code for t in tasks if not t.excluded], ['T-4', 'SUB-1'])
        self.assertEqual(len(http.calls), 1)

    def test_bad_lists_and_fields_fail_closed(self):
        for data in ({}, {'issue': []}, {'boardCode': 'OTHER', 'issue': []},
                     listing({}), listing(issue(), issue()), listing(issue(status=''))):
            with self.subTest(data=data), self.assertRaises(TrackerError):
                self.client(FakeHTTP(data)).issues('a')
        self.assertEqual(self.client(FakeHTTP(listing())).issues('a'), [])

    def test_bad_sprints_fail_closed(self):
        for data in ({}, {'sprints': None}, {'sprints': [{}]},
                     {'sprints': [dict(id='a', name='A', archived='false')]},
                     {'sprints': [dict(id='a', name='A', archived=False)] * 2}):
            with self.subTest(data=data), self.assertRaises(TrackerError):
                self.client(FakeHTTP(data)).sprints()


class TransportTests(unittest.TestCase):
    def test_reads_retry_three_times_and_all_requests_share_spacing(self):
        clock = Clock()
        starts = []
        http = FakeHTTP(OSError('fixture-token'), Response(429, {'Retry-After': '2'}, b'fixture-token'),
                        listing(issue()), {'success': True})
        def transport(*args):
            starts.append(clock.now)
            return http(*args)
        client = Client('fixture-token', transport, clock.time, clock.sleep)
        client.issues('a')
        client.move('TASK-1', 'a', 'b')
        self.assertEqual(len(starts), 4)
        self.assertGreaterEqual(starts[1] - starts[0], 1)
        self.assertGreaterEqual(starts[2] - starts[1], 2)
        self.assertTrue(all(b - a >= .2 for a, b in zip(starts, starts[1:])))

    def test_limiter_never_starts_more_than_five_in_one_second(self):
        clock = Clock()
        starts = []
        def transport(*args):
            starts.append(clock.now)
            return Response(200, {}, b'{"boardCode":"BOARD-4126","issue":[]}')
        client = Client('fixture-token', transport, clock.time, clock.sleep)
        for _ in range(20):
            client.issues('a')
        self.assertTrue(all(sum(start <= t < start + 1 for t in starts) <= 5 for start in starts))

    def test_bounded_reads_and_secret_free_error(self):
        http = FakeHTTP(OSError('fixture-token'), OSError('fixture-token'), OSError('fixture-token'))
        clock = Clock()
        with self.assertRaises(TrackerError) as error:
            Client('fixture-token', http, clock.time, clock.sleep).issues('a')
        self.assertEqual(len(http.calls), 3)
        self.assertNotIn('fixture-token', str(error.exception))

    def test_write_never_retries_timeout_5xx_or_malformed_success(self):
        for result in (TimeoutError(), Response(502, {}, b'fixture-token'),
                       Response(200, {}, b'not-json'), {'success': 1}, {}):
            http = FakeHTTP(result)
            clock = Clock()
            with self.assertRaises(TrackerError):
                Client('fixture-token', http, clock.time, clock.sleep).move('TASK-1', 'a', 'b')
            self.assertEqual(len(http.calls), 1)

    def test_redirect_is_blocked_without_forwarding_authorization(self):
        from sprint_transfer.api import NoRedirect
        self.assertIsNone(NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other.invalid'))

    def test_excessive_retry_after_stops_instead_of_waiting_forever(self):
        http = FakeHTTP(Response(429, {'retry-after': '99999'}, b''))
        clock = Clock()
        with self.assertRaises(TrackerError):
            Client('fixture-token', http, clock.time, clock.sleep).issues('a')
        self.assertLess(clock.now, 1)

    def test_incomplete_response_body_is_retried_on_read_and_uncertain_on_write(self):
        from http.client import IncompleteRead
        for method in ('GET', 'POST'):
            http = FakeHTTP(IncompleteRead(b''), listing())
            clock = Clock()
            client = Client('fixture-token', http, clock.time, clock.sleep)
            if method == 'GET':
                self.assertEqual(client.issues('a'), [])
                self.assertEqual(len(http.calls), 2)
            else:
                from sprint_transfer.api import Uncertain
                with self.assertRaises(Uncertain):
                    client.move('TASK-1', 'a', 'b')
                self.assertEqual(len(http.calls), 1)
