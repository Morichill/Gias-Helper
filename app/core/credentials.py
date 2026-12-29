"""Хранение API-ключей в системном хранилище учётных данных."""

import os

import keyring
from keyring.errors import KeyringError

SERVICE = "RB Tender Monitor"


def stored_key(provider: str) -> str | None:
    if os.name == "nt":
        from keyring.backends.Windows import WinVaultKeyring

        return WinVaultKeyring().get_password(SERVICE, provider)
    try:
        return keyring.get_password(SERVICE, provider)
    except KeyringError:
        return None


def save_key(provider: str, value: str) -> None:
    backend = keyring.get_keyring()
    if os.name == "nt":
        from keyring.backends.Windows import WinVaultKeyring

        backend = WinVaultKeyring()
    if value:
        backend.set_password(SERVICE, provider, value)
    elif backend.get_password(SERVICE, provider):
        backend.delete_password(SERVICE, provider)
