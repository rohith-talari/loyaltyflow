"""Apple Wallet PassKit (.pkpass) signing adapter (feature-flagged, optional)."""
import hashlib
import io
import json
import zipfile
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.serialization import pkcs7
from PIL import Image
from .base import WalletConfigurationError, WalletPassAdapter, WalletPassPayload


def _generate_minimal_icon_png(size: int = 58) -> bytes:
    img = Image.new("RGB", (size, size), color=(74, 23, 67))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _load_file_bytes(path_str: str, label: str) -> bytes:
    path = Path(path_str)
    if not path.is_file():
        raise WalletConfigurationError(f"Apple Wallet {label} not found: {path_str}")
    return path.read_bytes()


class AppleWalletAdapter(WalletPassAdapter):
    provider = "apple_wallet"

    def is_enabled(self, config: dict) -> bool:
        return bool(
            config.get("WALLET_PASSES_ENABLED")
            and config.get("APPLE_WALLET_ENABLED")
            and config.get("APPLE_WALLET_PASS_TYPE_ID")
            and config.get("APPLE_WALLET_TEAM_ID")
            and config.get("APPLE_WALLET_CERT_FILE")
            and config.get("APPLE_WALLET_KEY_FILE")
            and config.get("APPLE_WALLET_WWDR_CERT_FILE")
        )

    def build_save_link(self, payload: WalletPassPayload, config: dict) -> str | None:
        if not self.is_enabled(config):
            return None
        return f"/api/card/apple-pass"

    def build_pass_bytes(self, payload: WalletPassPayload, config: dict) -> bytes | None:
        if not self.is_enabled(config):
            return None
        pass_doc = {
            "formatVersion": 1,
            "passTypeIdentifier": config["APPLE_WALLET_PASS_TYPE_ID"],
            "teamIdentifier": config["APPLE_WALLET_TEAM_ID"],
            "organizationName": config.get("APPLE_WALLET_ORG_NAME") or payload.salon_name,
            "serialNumber": payload.customer_id,
            "description": f"{payload.salon_name} Loyalty Card",
            "backgroundColor": "rgb(42, 11, 39)",
            "foregroundColor": "rgb(255, 255, 255)",
            "labelColor": "rgb(255, 176, 0)",
            "storeCard": {
                "headerFields": [
                    {
                        "key": "stamps",
                        "label": "STAMPS",
                        "value": f"{payload.stamps_balance} / {payload.stamps_required}",
                    }
                ],
                "primaryFields": [
                    {"key": "salon", "label": "SALON", "value": payload.salon_name}
                ],
                "secondaryFields": [
                    {"key": "member", "label": "MEMBER", "value": payload.customer_name},
                    {"key": "reward", "label": "NEXT REWARD", "value": payload.reward_name},
                ],
            },
            "barcodes": [
                {
                    "format": "PKBarcodeFormatQR",
                    "message": payload.member_token,
                    "messageEncoding": "iso-8859-1",
                }
            ],
        }
        files = {
            "pass.json": json.dumps(pass_doc, separators=(",", ":")).encode("utf-8"),
            "icon.png": _generate_minimal_icon_png(29),
            "icon@2x.png": _generate_minimal_icon_png(58),
        }
        manifest = {name: hashlib.sha1(content).hexdigest() for name, content in files.items()}
        manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")

        cert = x509.load_pem_x509_certificate(_load_file_bytes(config["APPLE_WALLET_CERT_FILE"], "certificate"))
        wwdr = x509.load_pem_x509_certificate(_load_file_bytes(config["APPLE_WALLET_WWDR_CERT_FILE"], "WWDR certificate"))
        key_pw = config.get("APPLE_WALLET_KEY_PASSWORD")
        private_key = serialization.load_pem_private_key(
            _load_file_bytes(config["APPLE_WALLET_KEY_FILE"], "private key"),
            password=key_pw.encode("utf-8") if key_pw else None,
        )
        signature = (
            pkcs7.PKCS7SignatureBuilder()
            .set_data(manifest_bytes)
            .add_signer(cert, private_key, hashes.SHA256())
            .add_certificate(wwdr)
            .sign(serialization.Encoding.DER, [pkcs7.PKCS7Options.DetachedSignature])
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, content in files.items():
                zf.writestr(name, content)
            zf.writestr("manifest.json", manifest_bytes)
            zf.writestr("signature", signature)
        return buf.getvalue()
