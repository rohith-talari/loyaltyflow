from app import create_app
from app.extensions import db

app = create_app()


@app.shell_context_processor
def shell_context():
    from app.models import (
        AuditLog,
        ConsentRecord,
        Customer,
        CustomerInboxItem,
        CustomerProfile,
        DailyQr,
        IdempotencyKey,
        LoyaltyProgram,
        Message,
        PushSubscription,
        ReferralAward,
        RefreshToken,
        Reward,
        Salon,
        SalonService,
        SalonSettings,
        Staff,
        StampLedger,
        Visit,
    )

    return {
        "db": db,
        "SalonSettings": SalonSettings,
        "Salon": Salon,
        "Staff": Staff,
        "Customer": Customer,
        "CustomerProfile": CustomerProfile,
        "ConsentRecord": ConsentRecord,
        "LoyaltyProgram": LoyaltyProgram,
        "DailyQr": DailyQr,
        "Visit": Visit,
        "StampLedger": StampLedger,
        "ReferralAward": ReferralAward,
        "Reward": Reward,
        "SalonService": SalonService,
        "PushSubscription": PushSubscription,
        "CustomerInboxItem": CustomerInboxItem,
        "Message": Message,
        "IdempotencyKey": IdempotencyKey,
        "RefreshToken": RefreshToken,
        "AuditLog": AuditLog,
    }
