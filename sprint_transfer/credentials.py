"""OS-native generic credentials; no subprocess argv or plaintext fallback."""
import ctypes
import getpass
import sys
import warnings
from typing import Any, Callable, Optional, Protocol

SERVICE = 'ru.wb.tracker.sprint-transfer'
ACCOUNT = 'basic-token'


class StorageError(Exception):
    pass


class TokenStore(Protocol):
    def get(self) -> Optional[str]: ...
    def set(self, value: str) -> None: ...


def valid_token(value: str) -> bool:
    return bool(value) and all(33 <= ord(c) <= 126 for c in value)


def hidden_token(prompt: str) -> str:
    # getpass otherwise warns and silently falls back to echoing input.
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise StorageError('Скрытый ввод недоступен. Запустите в интерактивном терминале VS Code.') from None


def obtain_token(store: TokenStore, replace: bool = False,
                 prompt: Callable[[str], str] = hidden_token) -> str:
    value = None if replace else store.get()
    if value is None:
        value = prompt('Введите значение токена после Basic (скрытый ввод): ')
        if not valid_token(value):
            raise StorageError('Нужен непустой токен после Basic без пробелов и переносов строк.')
        store.set(value)
    if not valid_token(value):
        raise StorageError('Сохранённый токен имеет неверный формат. Используйте --replace-token.')
    return value


class MacOSStore:
    def __init__(self, security: Any = None, core: Any = None):
        try:
            if security is None:
                security = ctypes.CDLL('/System/Library/Frameworks/Security.framework/Security')
                core = ctypes.CDLL('/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation')
                pointer = ctypes.c_void_p
                uint = ctypes.c_uint32
                security.SecKeychainFindGenericPassword.argtypes = [
                    pointer, uint, ctypes.c_char_p, uint, ctypes.c_char_p,
                    ctypes.POINTER(uint), ctypes.POINTER(pointer), ctypes.POINTER(pointer)]
                security.SecKeychainAddGenericPassword.argtypes = [
                    pointer, uint, ctypes.c_char_p, uint, ctypes.c_char_p,
                    uint, pointer, ctypes.POINTER(pointer)]
                security.SecKeychainItemModifyAttributesAndData.argtypes = [pointer, pointer, uint, pointer]
                security.SecKeychainItemFreeContent.argtypes = [pointer, pointer]
                for name in ('SecKeychainFindGenericPassword', 'SecKeychainAddGenericPassword',
                             'SecKeychainItemModifyAttributesAndData', 'SecKeychainItemFreeContent'):
                    getattr(security, name).restype = ctypes.c_int32
                core.CFRelease.argtypes = [pointer]
                core.CFRelease.restype = None
        except (OSError, AttributeError):
            raise StorageError('Не удалось открыть «Связку ключей» macOS.') from None
        self.security = security
        self.core = core
        self.service = SERVICE.encode('utf-8')
        self.account = ACCOUNT.encode('utf-8')

    def _find(self, length: Any = None, data: Any = None, item: Any = None) -> int:
        return self.security.SecKeychainFindGenericPassword(
            None, len(self.service), self.service, len(self.account), self.account, length, data, item)

    @staticmethod
    def _check(status: int) -> None:
        if status != 0:
            raise StorageError('«Связка ключей» недоступна или доступ запрещён (код {}).'.format(status))

    def get(self) -> Optional[str]:
        length = ctypes.c_uint32()
        data = ctypes.c_void_p()
        status = self._find(ctypes.byref(length), ctypes.byref(data))
        if status == -25300:
            return None
        self._check(status)
        try:
            return ctypes.string_at(data, length.value).decode('utf-8')
        except UnicodeError:
            raise StorageError('Сохранённый токен повреждён. Используйте --replace-token.') from None
        finally:
            self.security.SecKeychainItemFreeContent(None, data)

    def set(self, value: str) -> None:
        encoded = value.encode('utf-8')
        item = ctypes.c_void_p()
        status = self._find(item=ctypes.byref(item))
        if status == -25300:
            status = self.security.SecKeychainAddGenericPassword(
                None, len(self.service), self.service, len(self.account), self.account,
                len(encoded), encoded, None)
            self._check(status)
            return
        self._check(status)
        try:
            self._check(self.security.SecKeychainItemModifyAttributesAndData(item, None, len(encoded), encoded))
        finally:
            self.core.CFRelease(item)


class FILETIME(ctypes.Structure):
    _fields_ = [('low', ctypes.c_uint32), ('high', ctypes.c_uint32)]


class CREDENTIALW(ctypes.Structure):
    _fields_ = [('Flags', ctypes.c_uint32), ('Type', ctypes.c_uint32),
                ('TargetName', ctypes.c_wchar_p), ('Comment', ctypes.c_wchar_p),
                ('LastWritten', FILETIME), ('CredentialBlobSize', ctypes.c_uint32),
                ('CredentialBlob', ctypes.POINTER(ctypes.c_ubyte)), ('Persist', ctypes.c_uint32),
                ('AttributeCount', ctypes.c_uint32), ('Attributes', ctypes.c_void_p),
                ('TargetAlias', ctypes.c_wchar_p), ('UserName', ctypes.c_wchar_p)]


class WindowsStore:
    def __init__(self, native: Any = None, last_error: Any = None):
        try:
            if native is None:
                native = ctypes.WinDLL('Advapi32.dll', use_last_error=True)  # type: ignore[attr-defined]
                last_error = ctypes.get_last_error  # type: ignore[attr-defined]
                native.CredReadW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                            ctypes.POINTER(ctypes.POINTER(CREDENTIALW))]
                native.CredReadW.restype = ctypes.c_int32
                native.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), ctypes.c_uint32]
                native.CredWriteW.restype = ctypes.c_int32
                native.CredFree.argtypes = [ctypes.c_void_p]
                native.CredFree.restype = None
        except (OSError, AttributeError):
            raise StorageError('Не удалось открыть Диспетчер учётных данных Windows.') from None
        self.native = native
        self.last_error = last_error

    def _error(self) -> StorageError:
        return StorageError('Диспетчер учётных данных недоступен или доступ запрещён (код {}).'.format(self.last_error()))

    def get(self) -> Optional[str]:
        credential = ctypes.POINTER(CREDENTIALW)()
        if not self.native.CredReadW(SERVICE, 1, 0, ctypes.byref(credential)):
            if self.last_error() == 1168:  # ERROR_NOT_FOUND only
                return None
            raise self._error()
        try:
            value = credential.contents
            return ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize).decode('utf-16-le')
        except UnicodeError:
            raise StorageError('Сохранённый токен повреждён. Используйте --replace-token.') from None
        finally:
            self.native.CredFree(credential)

    def set(self, value: str) -> None:
        encoded = value.encode('utf-16-le')
        if len(encoded) > 2560:
            raise StorageError('Токен превышает размер, поддерживаемый хранилищем Windows.')
        blob = (ctypes.c_ubyte * len(encoded)).from_buffer_copy(encoded)
        credential = CREDENTIALW()
        credential.Type = 1  # CRED_TYPE_GENERIC
        credential.TargetName = SERVICE
        credential.UserName = ACCOUNT
        credential.CredentialBlobSize = len(encoded)
        credential.CredentialBlob = ctypes.cast(blob, ctypes.POINTER(ctypes.c_ubyte))
        credential.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE, current user on this device
        try:
            if not self.native.CredWriteW(ctypes.byref(credential), 0):
                raise self._error()
        finally:
            ctypes.memset(blob, 0, len(encoded))


def platform_store() -> TokenStore:
    if sys.platform == 'darwin':
        return MacOSStore()
    if sys.platform == 'win32':
        return WindowsStore()
    raise StorageError('Поддерживаются только macOS и Windows; файловое хранение не используется.')
