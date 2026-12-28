"""Modular Wallet pass signing adapters (isolated behind feature flags)."""
from .base import WalletConfigurationError
from .factory import build_apple_pkpass, get_wallet_links, is_apple_wallet_active, is_google_wallet_active

__all__ = [
    "WalletConfigurationError",
    "get_wallet_links",
    "build_apple_pkpass",
    "is_apple_wallet_active",
    "is_google_wallet_active",
]
