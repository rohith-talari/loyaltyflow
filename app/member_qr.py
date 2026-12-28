"""Dedicated customer member_code generation, strict QR payload serialization/parsing, and loyalty badge tiers."""
import json
import re
import secrets
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse
from uuid import UUID

_CODE_DIGITS = "0123456789"
_FIRST_DIGITS = "123456789"
_MEMBER_CODE_RE = re.compile(r"^(?:\d{6,12}|CUST-[A-Z0-9]{2,8}-[A-Z0-9]{4,10})$")

BADGE_TIERS = (
    (0, "Bronze"),
    (4, "Silver"),
    (8, "Gold"),
    (16, "VIP"),
)

BADGE_THRESHOLDS = {name: threshold for threshold, name in BADGE_TIERS}
REFERRALS_PER_BADGE = 3


def serialize_badge_shelf(*, earned_rows: list, lifetime_stamps: int, referral_count: int = 0) -> dict:
    """Build full badge shelf (Bronze/Silver/Gold/VIP) with unlocked_at timestamps and progress to next tier."""
    earned_map = {r.badge: r.unlocked_at.isoformat() if r.unlocked_at else None for r in earned_rows}
    earned_count = max(0, int(lifetime_stamps or 0))
    ref_count = max(0, int(referral_count or 0))
    items = []
    highest_unlocked_idx = 0
    for idx, (threshold, name) in enumerate(BADGE_TIERS):
        unlocked = name in earned_map
        items.append(
            {
                "badge": name,
                "threshold": threshold,
                "unlocked": unlocked,
                "unlocked_at": earned_map.get(name),
            }
        )
        if unlocked or earned_count >= threshold:
            highest_unlocked_idx = max(highest_unlocked_idx, idx)

    next_badge = None
    next_threshold = None
    prev_threshold = BADGE_TIERS[highest_unlocked_idx][0]
    for idx in range(highest_unlocked_idx + 1, len(BADGE_TIERS)):
        threshold, name = BADGE_TIERS[idx]
        if name not in earned_map:
            next_badge = name
            next_threshold = threshold
            break

    if next_badge is not None and next_threshold is not None and next_threshold > prev_threshold:
        progress_pct = min(100, max(0, int(round(((earned_count - prev_threshold) / (next_threshold - prev_threshold)) * 100))))
        stamps_to_next = max(0, next_threshold - earned_count)
        referrals_to_next = REFERRALS_PER_BADGE - (ref_count % REFERRALS_PER_BADGE)
    else:
        progress_pct = 100
        stamps_to_next = 0
        referrals_to_next = 0

    return {
        "badges": items,
        "lifetime_stamps": earned_count,
        "next_badge": next_badge,
        "next_badge_threshold": next_threshold,
        "stamps_to_next_badge": stamps_to_next,
        "progress_pct": progress_pct,
        "referral_count": ref_count,
        "referrals_per_badge": REFERRALS_PER_BADGE,
        "referrals_to_next_badge": referrals_to_next,
    }


def _salon_prefix(salon_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", salon_name or "").upper()
    return (cleaned[:4] or "SLN").ljust(3, "X")


def generate_member_code(salon_name: str = "", length: int = 8) -> str:
    """Generate a unique numeric-only customer ID using digits 0-9 (first digit 1-9 so it never drops a leading 0)."""
    total = max(6, min(12, int(length)))
    first = secrets.choice(_FIRST_DIGITS)
    rest = "".join(secrets.choice(_CODE_DIGITS) for _ in range(total - 1))
    return f"{first}{rest}"


def build_member_qr_payload(*, salon_id, customer_id, member_code: str, token: str) -> str:
    """Strict compact JSON encoded into the customer's member QR code."""
    payload = {
        "v": 1,
        "type": "loyaltyflow_member",
        "salon_id": str(salon_id),
        "customer_id": str(customer_id),
        "member_code": member_code,
        "token": token,
    }
    return json.dumps(payload, separators=(",", ":"))


@dataclass(frozen=True)
class ParsedMemberQr:
    token: str | None = None
    member_code: str | None = None
    customer_id: str | None = None
    salon_id: str | None = None
    source: str = "raw"


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
        return True
    except (ValueError, TypeError):
        return False


def parse_member_qr_input(raw: str | None) -> ParsedMemberQr:
    """Parse member QR JSON payload, loyaltyflow:// URI, /card#<token> URL, member_code, UUID, or raw token."""
    text = str(raw or "").strip()
    if not text:
        return ParsedMemberQr(source="empty")

    # 1. Strict JSON QR payload
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                token = str(obj.get("token") or "").strip() or None
                member_code = str(obj.get("member_code") or "").strip().upper() or None
                customer_id = str(obj.get("customer_id") or "").strip() or None
                salon_id = str(obj.get("salon_id") or "").strip() or None
                if customer_id and not _is_uuid(customer_id):
                    customer_id = None
                if salon_id and not _is_uuid(salon_id):
                    salon_id = None
                return ParsedMemberQr(
                    token=token,
                    member_code=member_code,
                    customer_id=customer_id,
                    salon_id=salon_id,
                    source="json",
                )
        except json.JSONDecodeError:
            pass

    # 2. Relative /card#<token>
    if text.startswith("/card#"):
        tok = text[len("/card#"):].strip()
        return ParsedMemberQr(token=tok or None, source="card_url")

    # 3. Absolute URL (http(s)://.../card#<token>) or loyaltyflow:// URI
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme in ("http", "https") and parsed.fragment:
            return ParsedMemberQr(token=parsed.fragment.strip() or None, source="card_url")
        if parsed.scheme == "loyaltyflow":
            qs = parse_qs(parsed.query)
            tok = (qs.get("token") or [None])[0] or (parsed.fragment.strip() or None)
            mc = (qs.get("member_code") or [None])[0]
            cid = (qs.get("customer_id") or [None])[0]
            sid = (qs.get("salon_id") or [None])[0]
            return ParsedMemberQr(
                token=tok.strip() if tok else None,
                member_code=mc.strip().upper() if mc else None,
                customer_id=cid.strip() if (cid and _is_uuid(cid.strip())) else None,
                salon_id=sid.strip() if (sid and _is_uuid(sid.strip())) else None,
                source="uri",
            )

    # 4. Human-readable numeric member ID (digits 0-9) or legacy CUST-XXXX-XXXXXX
    upper = text.upper()
    if _MEMBER_CODE_RE.match(upper):
        return ParsedMemberQr(member_code=upper, source="member_code")

    # 5. Raw customer UUID
    if _is_uuid(text):
        return ParsedMemberQr(customer_id=text.lower(), source="customer_id")

    # 6. Raw opaque member token
    return ParsedMemberQr(token=text, source="raw_token")


def compute_loyalty_badge(
    *,
    lifetime_stamps: int,
    stamps_balance: int,
    stamps_required: int = 8,
    available_rewards_count: int = 0,
    earned_badges=None,
) -> dict:
    """Compute loyalty tier badge (respecting both stamp thresholds and permanent earned badges) and Reward Ready state."""
    earned = max(0, int(lifetime_stamps or 0))
    earned_set = set(earned_badges or ())
    tier_idx = 0
    for idx, (threshold, name) in enumerate(BADGE_TIERS):
        if earned >= threshold or name in earned_set:
            tier_idx = max(tier_idx, idx)

    tier = BADGE_TIERS[tier_idx][1]
    if tier_idx + 1 < len(BADGE_TIERS):
        next_threshold, next_badge = BADGE_TIERS[tier_idx + 1]
        stamps_to_next = max(0, next_threshold - earned)
    else:
        next_badge = None
        stamps_to_next = 0

    reward_ready = bool(available_rewards_count > 0 or stamps_balance >= stamps_required)
    display = f"{stamps_required}-stamp Reward Ready" if reward_ready else tier
    return {
        "tier": tier,
        "display": display,
        "reward_ready": reward_ready,
        "lifetime_stamps": earned,
        "next_badge": next_badge,
        "stamps_to_next_badge": stamps_to_next,
    }
