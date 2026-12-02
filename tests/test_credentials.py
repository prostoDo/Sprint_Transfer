import ctypes
import unittest
from sprint_transfer.credentials import MacOSStore, WindowsStore, StorageError, obtain_token


class MemoryStore:
    def __init__(self):
        self.token = None
        self.saves = []

    def get(self):
        return self.token

    def set(self, value):
        self.token = value
        self.saves.append(value)


class FakeWindows:
    def __init__(self):
        self.error = 1168
        self.saved = None
        self.freed = []

    def CredReadW(self, target, kind, flags, out):
        from sprint_transfer.credentials import CREDENTIALW
        if self.saved is None:
            return 0
        self.buffer = ctypes.create_string_buffer(self.saved)
        self.credential = CREDENTIALW()
        self.credential.CredentialBlobSize = len(self.saved)
        self.credential.CredentialBlob = ctypes.cast(self.buffer, ctypes.POINTER(ctypes.c_ubyte))
        ctypes.cast(out, ctypes.POINTER(ctypes.POINTER(CREDENTIALW)))[0] = ctypes.pointer(self.credential)
        return 1

    def CredWriteW(self, ptr, flags):
        from sprint_transfer.credentials import CREDENTIALW
        if self.error == 5:
            return 0
        value = ctypes.cast(ptr, ctypes.POINTER(CREDENTIALW)).contents
        self.saved = ctypes.string_at(value.CredentialBlob, value.CredentialBlobSize)
        self.persist = value.Persist
        return 1

    def CredFree(self, value):
        self.freed.append(value)


class FakeMac:
    def __init__(self):
        self.saved = None
        self.error = 0
        self.freed = 0
        self.released = 0

    def SecKeychainFindGenericPassword(self, keychain, slen, service, alen, account, length, data, item):
        if self.error:
            return self.error
        if self.saved is None:
            return -25300
        if length is not None:
            ctypes.cast(length, ctypes.POINTER(ctypes.c_uint32))[0] = len(self.saved)
        if data is not None:
            self.buffer = ctypes.create_string_buffer(self.saved)
            ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.cast(self.buffer, ctypes.c_void_p)
        if item is not None:
            ctypes.cast(item, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.c_void_p(42)
        return 0

    def SecKeychainAddGenericPassword(self, keychain, slen, service, alen, account, length, data, item):
        self.saved = ctypes.string_at(data, length)
        return self.error

    def SecKeychainItemModifyAttributesAndData(self, item, attrs, length, data):
        self.saved = ctypes.string_at(data, length)
        return self.error

    def SecKeychainItemFreeContent(self, attrs, data):
        self.freed += 1
        return 0

    def CFRelease(self, item):
        self.released += 1


class CredentialTests(unittest.TestCase):
    def test_first_repeated_and_replacement_on_both_platforms(self):
        win = FakeWindows()
        mac = FakeMac()
        for store in (WindowsStore(win, lambda: win.error), MacOSStore(mac, mac)):
            with self.subTest(store=type(store).__name__):
                inputs = iter(['first-fixture', 'new-fixture'])
                prompt = lambda text: next(inputs)
                self.assertEqual(obtain_token(store, False, prompt), 'first-fixture')
                self.assertEqual(obtain_token(store, False, lambda _: self.fail('unexpected prompt')), 'first-fixture')
                self.assertEqual(obtain_token(store, True, prompt), 'new-fixture')
                self.assertEqual(obtain_token(store, False, prompt), 'new-fixture')
        self.assertEqual(win.persist, 2)
        self.assertEqual(len(win.freed), 2)
        self.assertGreater(mac.freed, 0)
        self.assertGreater(mac.released, 0)

    def test_storage_errors_do_not_become_missing_tokens(self):
        win = FakeWindows()
        win.error = 5
        mac = FakeMac()
        mac.error = -25293
        for store in (WindowsStore(win, lambda: win.error), MacOSStore(mac, mac)):
            with self.assertRaises(StorageError):
                store.get()
            with self.assertRaises(StorageError):
                store.set('fixture-secret')

    def test_invalid_token_is_not_saved(self):
        for token in ('', 'Basic token', 'bad\nvalue', 'токен'):
            store = MemoryStore()
            with self.assertRaises(StorageError):
                obtain_token(store, False, lambda _: token)
            self.assertEqual(store.saves, [])
