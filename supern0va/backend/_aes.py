"""Tiny pycryptodome-style AES-CBC on top of `cryptography` (so the program needs no pycryptodome)."""
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


class _CBC:
    def __init__(self, key, iv):
        self.key, self.iv = key, iv

    def encrypt(self, data):
        e = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).encryptor()
        return e.update(data) + e.finalize()

    def decrypt(self, data):
        d = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).decryptor()
        return d.update(data) + d.finalize()


class AES:
    MODE_CBC = 2

    @staticmethod
    def new(key, mode, iv):
        assert mode == AES.MODE_CBC
        return _CBC(bytes(key), bytes(iv))
