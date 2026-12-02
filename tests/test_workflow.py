import json
import unittest
from sprint_transfer.api import Client, Response
from sprint_transfer.workflow import run
from tests.test_api import FakeHTTP, Clock, issue, listing

SPRINTS = {'sprints': [dict(id='source', name='Исходный', archived=False),
                       dict(id='target', name='Целевой', archived=False)]}


class WorkflowTests(unittest.TestCase):
    def execute(self, replies, answers=('1', '2', 'да')):
        http = FakeHTTP(*replies)
        clock = Clock()
        output = []
        entries = iter(answers)
        def read(prompt):
            value = next(entries)
            if isinstance(value, BaseException):
                raise value
            return value
        result = run(Client('fixture-token', http, clock.time, clock.sleep), read, output.append)
        return result, http, '\n'.join(output)

    def test_confirmed_transfer_uses_frozen_preview_and_one_issue_payload(self):
        result, http, output = self.execute([SPRINTS, listing(issue()),
                                            listing(issue(), issue('NEW-1')), {'success': True}])
        posts = [c for c in http.calls if c[0] == 'POST']
        self.assertEqual(len(posts), 1)
        self.assertEqual(json.loads(posts[0][3]), {'from': 'source', 'to': 'target', 'issueCode': ['TASK-1']})
        self.assertEqual(result, 0)
        self.assertIn('Перенесена', output)

    def test_decline_interrupt_and_empty_never_write(self):
        for answer in ('нет', EOFError(), KeyboardInterrupt()):
            with self.subTest(answer=answer):
                result, http, output = self.execute([SPRINTS, listing(issue())], ('1', '2', answer))
                self.assertFalse(any(c[0] == 'POST' for c in http.calls))
        result, http, output = self.execute([SPRINTS, listing(issue(status='DONE'))], ('1', '2'))
        self.assertIn('Нет задач', output)

    def test_selection_reprompts_and_rejects_same_sprint(self):
        result, http, output = self.execute([SPRINTS, listing()], ('x', '0', '1', '1', '3', '2'))
        self.assertEqual(result, 0)
        self.assertIn('отличаться', output)

    def test_changed_status_and_departed_task_are_skipped(self):
        result, http, output = self.execute([SPRINTS, listing(issue(), issue('TASK-2')),
                                            listing(issue(status=' DONE ')), listing()])
        self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), 0)
        self.assertIn('статус', output)
        self.assertIn('исходном', output)

    def test_reconciles_every_membership_and_continues_without_duplicate_write(self):
        for in_source, in_target in ((True, True), (False, False), (True, False), (False, True)):
            with self.subTest(source=in_source, target=in_target):
                result, http, output = self.execute([
                    SPRINTS, listing(issue(), issue('TASK-2')), listing(issue()), TimeoutError(),
                    listing(*([issue()] if in_source else [])),
                    listing(*([issue()] if in_target else [])),
                    listing(issue('TASK-2')), {'success': True}])
                self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), 2)
                self.assertIn('TASK-2', output)
                self.assertEqual(result, 0 if in_target and not in_source else 1)
                self.assertIn('проверено' if in_target and not in_source else 'Неизвестно', output)

    def test_false_success_and_individual_error_continue(self):
        for failure in ({'success': False}, Response(422, {}, b'secret')):
            result, http, output = self.execute([SPRINTS, listing(issue(), issue('TASK-2')),
                                                listing(issue()), failure,
                                                listing(issue('TASK-2')), {'success': True}])
            self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), 2)
            self.assertEqual(result, 1)
            self.assertIn('Ошибка', output)
            self.assertNotIn('secret', output)

    def test_auth_failure_and_failed_reconciliation_stop_with_remaining_reported(self):
        for failures in ([Response(401, {}, b'fixture-token')],
                         [TimeoutError(), OSError(), OSError(), OSError()]):
            result, http, output = self.execute([SPRINTS, listing(issue(), issue('TASK-2')),
                                                listing(issue())] + failures)
            self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), 1)
            self.assertEqual(result, 1)
            self.assertIn('Не обработана', output)
            self.assertNotIn('fixture-token', output)

    def test_task_specific_denial_continues_but_operation_denial_stops(self):
        for probe, expected_posts in ((Response(403, {}, b''), 2), ({'id': 'TASK-1'}, 1)):
            replies = [SPRINTS, listing(issue(), issue('TASK-2')), listing(issue()),
                       Response(403, {}, b''), listing(issue()), listing(), probe]
            if expected_posts == 2:
                replies += [listing(issue('TASK-2')), {'success': True}]
            result, http, output = self.execute(replies)
            self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), expected_posts)

    def test_denied_reconciliation_stops_without_access_probe_or_new_post(self):
        replies = [SPRINTS, listing(issue(), issue('TASK-2')), listing(issue()), TimeoutError(),
                   Response(403, {}, b'')]
        # Any additional request is a bug: reconciliation itself is unavailable.
        result, http, output = self.execute(replies)
        self.assertEqual(len(http.calls), 5)
        self.assertEqual(result, 1)
        self.assertIn('Неизвестно', output)
        self.assertIn('Не обработана', output)

    def test_rejected_authorization_is_an_error_not_an_unknown_write(self):
        result, http, output = self.execute([SPRINTS, listing(issue()), listing(issue()), Response(401, {}, b'')])
        self.assertIn('TASK-1 | Название | В работе | Ошибка:', output)
        self.assertNotIn('TASK-1 | Название | В работе | Неизвестно:', output)

    def test_unavailable_board_and_too_few_sprints_stop_without_selection(self):
        for response in ({'sprints': []}, {'sprints': SPRINTS['sprints'][:1]},
                         Response(403, {}, b'secret'), Response(404, {}, b'secret')):
            with self.subTest(response=response):
                result, http, output = self.execute([response], ())
                self.assertEqual(result, 1)
                self.assertEqual(len(http.calls), 1)
                self.assertEqual(http.calls[0][0], 'GET')
                self.assertNotIn('secret', output)
