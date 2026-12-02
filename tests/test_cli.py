import getpass
import io
import unittest
import warnings
from contextlib import redirect_stdout
from unittest.mock import patch
from sprint_transfer.cli import main, safe_output
from sprint_transfer.credentials import hidden_token, StorageError
from tests.test_credentials import MemoryStore


class CLITests(unittest.TestCase):
    def test_replace_only_saves_without_http_request(self):
        store = MemoryStore()
        with patch('sprint_transfer.cli.platform_store', return_value=store), \
             patch('sprint_transfer.credentials.getpass.getpass', return_value='fixture-token'), \
             patch('sprint_transfer.cli.run') as run, redirect_stdout(io.StringIO()):
            self.assertEqual(main(['--replace-token']), 0)
        self.assertEqual(store.token, 'fixture-token')
        run.assert_not_called()

    def test_non_hidden_fallback_is_refused(self):
        def fallback(prompt):
            warnings.warn('cannot hide input', getpass.GetPassWarning)
            self.fail('must not proceed with echoed input')
        with patch('sprint_transfer.credentials.getpass.getpass', side_effect=fallback):
            with self.assertRaises(StorageError):
                hidden_token('prompt')

    def test_output_redacts_secret_and_terminal_controls(self):
        output = io.StringIO()
        with redirect_stdout(output):
            safe_output('fixture-token')('name fixture-token \x1b[31m\rstatus')
        self.assertNotIn('fixture-token', output.getvalue())
        self.assertNotIn('\x1b', output.getvalue())
        self.assertNotIn('\r', output.getvalue())

    def test_native_store_flows_reach_preview_with_the_current_basic_token(self):
        from sprint_transfer.api import Client
        from sprint_transfer.workflow import run
        from sprint_transfer.credentials import MacOSStore, WindowsStore
        from tests.test_credentials import FakeMac, FakeWindows
        from tests.test_api import FakeHTTP, Clock, listing
        from tests.test_workflow import SPRINTS
        win, mac = FakeWindows(), FakeMac()
        for store in (WindowsStore(win, lambda: win.error), MacOSStore(mac, mac)):
            with self.subTest(store=type(store).__name__):
                for index, (token, replacing) in enumerate((('first-fixture', False), ('first-fixture', False), ('new-fixture', True))):
                    if replacing:
                        with patch('sprint_transfer.cli.platform_store', return_value=store), \
                             patch('sprint_transfer.credentials.getpass.getpass', return_value=token), \
                             redirect_stdout(io.StringIO()):
                            self.assertEqual(main(['--replace-token']), 0)
                    http = FakeHTTP(SPRINTS, listing())
                    clock = Clock()
                    client = Client(token, http, clock.time, clock.sleep)
                    answers = iter(['1', '2'])
                    with patch('sprint_transfer.cli.platform_store', return_value=store), \
                         patch('sprint_transfer.credentials.getpass.getpass', return_value=token) as prompt, \
                         patch('sprint_transfer.cli.Client', return_value=client) as factory, \
                         patch('sprint_transfer.cli.run', side_effect=lambda c, write: run(c, lambda _: next(answers), write)), \
                         redirect_stdout(io.StringIO()) as output:
                        self.assertEqual(main([]), 0)
                        self.assertIn('Нет задач', output.getvalue())
                        factory.assert_called_once_with(token)
                        self.assertEqual(prompt.call_count, 1 if index == 0 else 0)
                    self.assertTrue(all(call[2]['Authorization'] == 'Basic ' + token for call in http.calls))
                    self.assertTrue(all(call[0] == 'GET' for call in http.calls))

    def test_interruption_during_final_report_never_claims_no_transfer(self):
        from sprint_transfer.api import Client
        from sprint_transfer.workflow import run
        from tests.test_api import FakeHTTP, Clock, issue, listing
        from tests.test_workflow import SPRINTS
        store = MemoryStore()
        store.token = 'fixture-token'
        http = FakeHTTP(SPRINTS, listing(issue()), listing(issue()), {'success': True})
        clock = Clock()
        client = Client('fixture-token', http, clock.time, clock.sleep)
        answers = iter(['1', '2', 'да'])
        def write(message):
            if message == '\nИтог:':
                raise KeyboardInterrupt()
            print(message)
        with patch('sprint_transfer.cli.platform_store', return_value=store), \
             patch('sprint_transfer.cli.Client', return_value=client), \
             patch('sprint_transfer.cli.safe_output', return_value=write), \
             patch('sprint_transfer.cli.run', side_effect=lambda c, write: run(c, lambda _: next(answers), write)), \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([]), 1)
        self.assertEqual(len([c for c in http.calls if c[0] == 'POST']), 1)
        self.assertNotIn('Перенос не выполнялся', output.getvalue())
        self.assertIn('проверьте оба спринта', output.getvalue())
