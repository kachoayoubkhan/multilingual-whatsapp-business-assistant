import re
import secrets
from datetime import timedelta

from sqlalchemy import select

from whatsapp_assistant.core.security import token_hash
from whatsapp_assistant.db.business import Customer, Supplier, User
from whatsapp_assistant.db.finance import FinancialDocument
from whatsapp_assistant.db.jobs import WhatsAppConfirmation
from whatsapp_assistant.db.whatsapp import WhatsAppChannel, WhatsAppIdentity
from whatsapp_assistant.schemas.finance import Confirmation
from whatsapp_assistant.services import finance
from whatsapp_assistant.services.common import DomainError, atomic, lock_business, owned
from whatsapp_assistant.services.outbox import add_outbound, now_utc, utc


def request_confirmation(session, user, channel_id, document_id, key, *, language="en"):
    from whatsapp_assistant.db.jobs import WhatsAppOutbound

    with atomic(session):
        lock_business(session, user.business_id)
        channel = owned(session, WhatsAppChannel, user.business_id, channel_id, active=True)
        document = owned(session, FinancialDocument, user.business_id, document_id)
        identity = session.scalar(
            select(WhatsAppIdentity).where(
                WhatsAppIdentity.business_id == user.business_id,
                WhatsAppIdentity.channel_id == channel.id,
                WhatsAppIdentity.user_id == user.id,
            )
        )
        if identity is None:
            raise DomainError(409, "Link the owner's WhatsApp sender identity first")
        previous = session.scalar(
            select(WhatsAppOutbound).where(
                WhatsAppOutbound.business_id == user.business_id,
                WhatsAppOutbound.request_key == f"review:{key}:0",
            )
        )
        if previous:
            # Keys cannot be used to review a different document or channel.
            if previous.channel_id != channel.id or not previous.text.startswith(
                f"Document {document.id}\n"
            ):
                raise DomainError(409, "Confirmation request key already used")
            return {"state": "queued", "outbound_id": str(previous.id)}
        if document.status != "draft":
            raise DomainError(409, "Only draft documents can be reviewed")
        record = session.scalar(
            select(WhatsAppConfirmation).where(
                WhatsAppConfirmation.business_id == user.business_id,
                WhatsAppConfirmation.document_id == document.id,
                WhatsAppConfirmation.channel_id == channel.id,
                WhatsAppConfirmation.user_id == user.id,
            )
        )
        if record and utc(record.expires_at) > now_utc() and not record.consumed_at:
            raise DomainError(409, "This draft already has an active WhatsApp review")
        nonce = secrets.token_hex(16)
        if record is None:
            record = WhatsAppConfirmation(
                business_id=user.business_id,
                document_id=document.id,
                channel_id=channel.id,
                user_id=user.id,
                wa_id=identity.wa_id,
            )
            session.add(record)
        record.token_hash, record.wa_id = token_hash(nonce), identity.wa_id
        record.expires_at, record.consumed_at = now_utc() + timedelta(hours=24), None
        view = finance.document_view(session, document)
        lines = [
            f"Document {document.id}",
            f"{document.kind.upper()} {document.reference}",
            f"Total {document.amount} {document.currency}; paid now {document.paid_amount}",
            document.description,
        ]
        if language == "ur":
            lines[1:3] = [
                f"لین دین: {document.kind} {document.reference}",
                f"کل رقم {document.amount} {document.currency}؛ ادا شدہ {document.paid_amount}",
            ]
        elif language == "hi":
            lines[1:3] = [
                f"लेनदेन: {document.kind} {document.reference}",
                f"कुल रकम {document.amount} {document.currency}; भुगतान {document.paid_amount}",
            ]
        if document.customer_id:
            party = owned(session, Customer, user.business_id, document.customer_id)
            lines.append(f"Customer: {party.name} ({party.code})")
        if document.supplier_id:
            party = owned(session, Supplier, user.business_id, document.supplier_id)
            lines.append(f"Supplier: {party.name} ({party.code})")
        lines += [
            f"{line.product_sku} {line.product_name}: {line.quantity} {line.unit}"
            f" x {line.unit_price} = {line.line_total}"
            for line in view.lines
        ]
        instruction = f"Reply CONFIRM {nonce} to post, or CANCEL {nonce}. Expires in 24 hours."
        if language == "ur":
            instruction = (
                f"تصدیق کے لیے CONFIRM {nonce} لکھیں، یا CANCEL {nonce}۔ 24 گھنٹے تک مؤثر ہے۔"
            )
        elif language == "hi":
            instruction = f"पुष्टि के लिए CONFIRM {nonce} लिखें, या CANCEL {nonce}। 24 घंटे तक मान्य।"
        lines.append(instruction)
        chunks, current = [], ""
        for line in lines:
            if len(current) + len(line) + 1 > 3600:
                chunks.append(current)
                current = ""
            current += line + "\n"
        if current:
            chunks.append(current)
        out = [
            add_outbound(session, channel, identity.wa_id, text, f"review:{key}:{index}")
            for index, text in enumerate(chunks)
        ]
        result = {"state": "queued", "outbound_id": str(out[0].id)}
    return result


def handle_confirmation(session, inbound):
    command = inbound.interactive_id or inbound.text or ""
    match = re.fullmatch(r"(confirm|cancel)[: ]([a-f0-9]{32})", command.strip(), re.IGNORECASE)
    if not match:
        return None
    action, nonce = match.group(1).lower(), match.group(2).lower()
    record = session.scalar(
        select(WhatsAppConfirmation).where(
            WhatsAppConfirmation.business_id == inbound.business_id,
            WhatsAppConfirmation.channel_id == inbound.channel_id,
            WhatsAppConfirmation.wa_id == inbound.sender,
            WhatsAppConfirmation.token_hash == token_hash(nonce),
        )
    )
    if not record or utc(record.expires_at) < now_utc():
        return "This confirmation is invalid or expired. No operation was posted."
    user = session.scalar(
        select(User)
        .join(
            WhatsAppIdentity,
            (
                (WhatsAppIdentity.user_id == User.id)
                & (WhatsAppIdentity.business_id == User.business_id)
            ),
        )
        .where(
            User.id == record.user_id,
            User.business_id == inbound.business_id,
            User.active.is_(True),
            User.role == "owner",
            WhatsAppIdentity.channel_id == inbound.channel_id,
            WhatsAppIdentity.wa_id == inbound.sender,
        )
    )
    if user is None:
        return "This sender is not authorized to confirm the operation."
    if record.consumed_at:
        return "This operation was already handled. No duplicate posting was made."
    document = owned(session, FinancialDocument, inbound.business_id, record.document_id)
    try:
        with session.begin_nested():
            if action == "confirm":
                finance.confirm_document(
                    session,
                    user,
                    document.id,
                    Confirmation(
                        confirmed=True,
                        expected_total=document.amount,
                        expected_currency=document.currency,
                    ),
                )
            else:
                finance.cancel_document(session, user, document.id, "Cancelled via WhatsApp")
    except DomainError:
        return "The operation could not be completed. No changes were posted; contact the owner."
    record.consumed_at = now_utc()
    state = "posted" if action == "confirm" else "cancelled"
    return f"Operation {document.reference} {state} successfully."
