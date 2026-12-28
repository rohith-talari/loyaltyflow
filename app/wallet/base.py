"""Abstract interface for external Wallet pass signing adapters."""
from abc import ABC, abstractmethod
from dataclasses import dataclass


class WalletConfigurationError(RuntimeError):
    """Raised when a wallet adapter is enabled without valid signing credentials."""


@dataclass(frozen=True)
class WalletPassPayload:
    salon_id: str
    salon_name: str
    customer_id: str
    customer_name: str
    member_token: str
    card_url: str
    stamps_balance: int
    stamps_required: int
    reward_name: str


class WalletPassAdapter(ABC):
    provider: str

    @abstractmethod
    def is_enabled(self, config: dict) -> bool:
        raise NotImplementedError

    @abstractmethod
    def build_save_link(self, payload: WalletPassPayload, config: dict) -> str | None:
        raise NotImplementedError

    def build_pass_bytes(self, payload: WalletPassPayload, config: dict) -> bytes | None:
        return None
