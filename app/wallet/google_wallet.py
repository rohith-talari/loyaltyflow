"""Google Wallet RS256 JWT pass signing adapter (feature-flagged, optional)."""
import base64
import json
import time
from pathlib import Path
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from .base import WalletConfigurationError, WalletPassAdapter, WalletPassPayload


def _b64url(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def _load_service_account(config: dict) -> dict:
    inline = config.get("GOOGLE_WALLET_KEY_JSON")
    if inline:
        try:
            return json.loads(inline)
        except json.JSONDecodeError as exc:
            raise WalletConfigurationError("GOOGLE_WALLET_KEY_JSON is not valid JSON") from exc
    key_file = config.get("GOOGLE_WALLET_KEY_FILE")
    if not key_file:
        raise WalletConfigurationError("Configure GOOGLE_WALLET_KEY_FILE or GOOGLE_WALLET_KEY_JSON")
    path = Path(key_file)
    if not path.is_file():
        raise WalletConfigurationError(f"Google Wallet key file not found: {key_file}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise WalletConfigurationError("Unable to read Google Wallet service account key") from exc


class GoogleWalletAdapter(WalletPassAdapter):
    provider = "google_wallet"

    def is_enabled(self, config: dict) -> bool:
        return bool(
            config.get("WALLET_PASSES_ENABLED")
            and config.get("GOOGLE_WALLET_ENABLED")
            and config.get("GOOGLE_WALLET_ISSUER_ID")
            and (config.get("GOOGLE_WALLET_KEY_FILE") or config.get("GOOGLE_WALLET_KEY_JSON"))
        )

    def build_save_link(self, payload: WalletPassPayload, config: dict) -> str | None:
        if not self.is_enabled(config):
            return None
        issuer = config["GOOGLE_WALLET_ISSUER_ID"]
        account = _load_service_account(config)
        class_id = f"{issuer}.salon_{payload.salon_id.replace('-', '')}"
        object_id = f"{issuer}.member_{payload.customer_id.replace('-', '')}"
        text = lambda v: {"defaultValue": {"language": "en", "value": v}}

        claims = {
            "iss": account["client_email"],
            "aud": "google",
            "typ": "savetowallet",
            "iat": int(time.time()),
            "payload": {
                "genericClasses": [{"id": class_id}],
                "genericObjects": [
                    {
                        "id": object_id,
                        "classId": class_id,
                        "cardTitle": text(payload.salon_name),
                        "header": text(payload.customer_name),
                        "subheader": text(f"{payload.stamps_balance}/{payload.stamps_required} stamps"),
                        "hexBackgroundColor": "#3b1036",
                        "barcode": {"type": "QR_CODE", "value": payload.member_token},
                        "linksModuleData": {
                            "uris": [
                                {
                                    "id": "card",
                                    "description": f"View stamps ({payload.reward_name})",
                                    "uri": payload.card_url,
                                }
                            ]
                        },
                    }
                ],
            },
        }
        header_b64 = _b64url(b'{"alg":"RS256","typ":"JWT"}')
        claims_b64 = _b64url(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
        unsigned = header_b64 + b"." + claims_b64
        key = serialization.load_pem_private_key(account["private_key"].encode("utf-8"), password=None)
        signature = key.sign(unsigned, padding.PKCS1v15(), hashes.SHA256())
        return "https://pay.google.com/gp/v/save/" + (unsigned + b"." + _b64url(signature)).decode("ascii")
