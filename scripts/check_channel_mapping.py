"""Read-only local channel readiness; no Graph requests or identifiers printed."""

import json
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, func, select

from whatsapp_assistant.core.config import Settings
from whatsapp_assistant.db.business import User
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppIdentity


def main():
    root = Path(__file__).resolve().parents[1]
    values = dotenv_values(root / ".env")
    settings = Settings(_env_file=root / ".env")
    phone = values.get("WHATSAPP_PHONE_NUMBER_ID")
    waba = values.get("WHATSAPP_WABA_ID") or values.get("WABA_ID")
    report = {
        "phone_id_configured": bool(phone),
        "waba_id_configured": bool(waba),
        "access_token_present": bool(settings.whatsapp_access_token.get_secret_value()),
        "remote_ownership_and_account_state": "not_checked_no_meta_requests",
        "read_only": True,
    }
    engine = create_engine(
        settings.database_url, hide_parameters=True, connect_args={"connect_timeout": 3}
    )
    try:
        with engine.connect() as connection:
            report["registered_channel_count"] = connection.scalar(
                select(func.count()).select_from(WhatsAppChannel)
            )
            if phone and waba:
                row = connection.execute(
                    select(
                        WhatsAppChannel.id, WhatsAppChannel.active, WhatsAppChannel.integration_mode
                    ).where(
                        WhatsAppChannel.phone_number_id == phone, WhatsAppChannel.waba_id == waba
                    )
                ).first()
                report["configured_pair_mapped"] = row is not None
                if row:
                    report["active"] = row.active
                    report["mode"] = row.integration_mode
                    report["owner_identity_present"] = bool(
                        connection.scalar(
                            select(func.count())
                            .select_from(WhatsAppIdentity)
                            .join(
                                User,
                                (User.id == WhatsAppIdentity.user_id)
                                & (User.business_id == WhatsAppIdentity.business_id),
                            )
                            .where(
                                WhatsAppIdentity.channel_id == row.id,
                                User.active.is_(True),
                                User.role == "owner",
                            )
                        )
                    )
        print(json.dumps(report))
        return 0
    except Exception:
        print(json.dumps({"read_only": True, "error": "local_database_check_failed"}))
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
