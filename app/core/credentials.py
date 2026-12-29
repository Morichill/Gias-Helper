"""Хранение API-ключей в диспетчере учётных данных Windows."""

SERVICE = "RB Tender Monitor"


def stored_key(provider: str) -> str | None:
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring().get_password(SERVICE, provider)


def save_key(provider: str, value: str) -> None:
    from keyring.backends.Windows import WinVaultKeyring

    backend = WinVaultKeyring()
    if value:
        backend.set_password(SERVICE, provider, value)
    elif backend.get_password(SERVICE, provider):
        backend.delete_password(SERVICE, provider)
