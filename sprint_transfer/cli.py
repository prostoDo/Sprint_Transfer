"""Console entry point with secret-safe output."""
import argparse
import sys
import unicodedata
from typing import Callable, List, Optional
from .api import Client, TrackerError
from .credentials import StorageError, obtain_token, platform_store
from .workflow import run


def safe_output(token: str) -> Callable[[str], None]:
    def write(message: str) -> None:
        redacted = message.replace(token, '[скрыто]') if token else message
        cleaned = ''.join(c for c in redacted if c in '\n\t' or not unicodedata.category(c).startswith('C'))
        print(cleaned)
    return write


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description='Перенос задач между активными спринтами BOARD-4126.')
    parser.add_argument('--replace-token', action='store_true',
                        help='Заменить токен в системном хранилище и завершить без запросов API.')
    args = parser.parse_args(argv)
    if sys.platform == 'win32':
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8', errors='replace')
    workflow_started = False
    try:
        token = obtain_token(platform_store(), args.replace_token)
        if args.replace_token:
            print('Токен заменён. При следующем запуске будет использовано новое значение.')
            return 0
        workflow_started = True
        return run(Client(token), write=safe_output(token))
    except (StorageError, TrackerError) as error:
        print('Выполнение остановлено: ' + str(error))
        return 1
    except (EOFError, KeyboardInterrupt):
        if workflow_started:
            print('\nВыполнение прервано. Перенос мог начаться; проверьте оба спринта перед повторным запуском.')
            return 1
        print('\nВвод прерван. Перенос не выполнялся.')
        return 0
    except Exception:
        # Never dump a transport, native error or traceback containing a secret.
        print('Непредвиденная ошибка. Выполнение остановлено; если перенос начался, проверьте оба спринта.')
        return 1
