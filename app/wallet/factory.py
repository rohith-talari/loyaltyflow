"""Feature-flag dispatcher for modular Wallet pass adapters."""
from flask import current_app
from .apple_wallet import AppleWalletAdapter
from .base import WalletConfigurationError, WalletPassPayload
from .google_wallet import GoogleWalletAdapter

_google = GoogleWalletAdapter()
_apple = AppleWalletAdapter()


def is_google_wallet_active(config=None) -> bool:
    cfg = config if config is not None else current_app.config
    return _google.is_enabled(cfg)


def is_apple_wallet_active(config=None) -> bool:
    cfg = config if config is not None else current_app.config
    return _apple.is_enabled(cfg)


def _payload_for(salon, customer, program, member_token: str) -> WalletPassPayload:
    base_url = current_app.config["PUBLIC_FRONTEND_BASE_URL"]
    return WalletPassPayload(
        salon_id=str(salon.id),
        salon_name=salon.name,
        customer_id=str(customer.id),
        customer_name=customer.display_name,
        member_token=member_token,
        card_url=f"{base_url}/card#{member_token}",
        stamps_balance=customer.stamps_balance,
        stamps_required=program.stamps_required,
        reward_name=program.reward_name,
    )


def get_wallet_links(salon, customer, program, member_token: str) -> dict:
    """Return wallet links when feature flag is enabled; opaque member token remains default."""
    cfg = current_app.config
    result = {
        "enabled": bool(cfg.get("WALLET_PASSES_ENABLED")),
        "default_credential": "opaque_member_token",
        "google_wallet_url": None,
        "apple_wallet_url": None,
    }
    if not cfg.get("WALLET_PASSES_ENABLED"):
        return result

    payload = _payload_for(salon, customer, program, member_token)
    try:
        result["google_wallet_url"] = _google.build_save_link(payload, cfg)
    except WalletConfigurationError as exc:
        current_app.logger.warning("google_wallet_disabled", extra={"fields": {"reason": str(exc)}})
    try:
        result["apple_wallet_url"] = _apple.build_save_link(payload, cfg)
    except WalletConfigurationError as exc:
        current_app.logger.warning("apple_wallet_disabled", extra={"fields": {"reason": str(exc)}})
    return result


def build_apple_pkpass(salon, customer, program, member_token: str) -> bytes | None:
    cfg = current_app.config
    if not cfg.get("WALLET_PASSES_ENABLED") or not _apple.is_enabled(cfg):
        return None
    return _apple.build_pass_bytes(_payload_for(salon, customer, program, member_token), cfg)
