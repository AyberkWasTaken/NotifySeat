"""Local security & payment data encryption utilities."""
import base64
import os
import getpass
import hashlib
from typing import Optional


def _get_machine_key() -> bytes:
    """Generates a reproducible machine-bound key for local obfuscation."""
    username = getpass.getuser()
    salt = "notifyseat-pci-safe-local-key"
    return hashlib.sha256(f"{username}-{salt}".encode("utf-8")).digest()


def mask_card_number(card_number: str) -> str:
    """Returns a masked representation of a credit card number (e.g. **** **** **** 4242)."""
    digits = "".join(c for c in str(card_number) if c.isdigit())
    if len(digits) >= 4:
        last4 = digits[-4:]
        return f"**** **** **** {last4}"
    return "****"


def encrypt_local_data(plaintext: str) -> str:
    """
    Encrypts local sensitive strings (such as card numbers) using machine-bound XOR encryption.
    Prevents plaintext storage in JSON files.
    """
    if not plaintext:
        return ""
    key = _get_machine_key()
    raw = plaintext.encode("utf-8")
    encrypted = bytes([b ^ key[i % len(key)] for i, b in enumerate(raw)])
    return base64.b64encode(encrypted).decode("utf-8")


def decrypt_local_data(encrypted_str: str) -> str:
    """Decrypts strings encrypted via encrypt_local_data."""
    if not encrypted_str:
        return ""
    try:
        key = _get_machine_key()
        raw = base64.b64decode(encrypted_str.encode("utf-8"))
        decrypted = bytes([b ^ key[i % len(key)] for i, b in enumerate(raw)])
        return decrypted.decode("utf-8")
    except Exception:
        return ""
