import re
import unicodedata
from datetime import timedelta
from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy import func, or_, select

from whatsapp_assistant.adapters.meta import ProviderError
from whatsapp_assistant.adapters.understanding import understanding_provider
from whatsapp_assistant.db.business import Business, Customer, Product, Supplier, User
from whatsapp_assistant.db.conversations import AssistantConversation, AssistantTurn, ProductAlias
from whatsapp_assistant.db.finance import FinancialDocument
from whatsapp_assistant.db.whatsapp import WhatsAppIdentity, WhatsAppInbound
from whatsapp_assistant.schemas.finance import DocumentInput
from whatsapp_assistant.schemas.understanding import BusinessExtraction
from whatsapp_assistant.services import finance
from whatsapp_assistant.services.common import DomainError
from whatsapp_assistant.services.confirmations import request_confirmation
from whatsapp_assistant.services.language_policy import canonical_unit, currency_evidence
from whatsapp_assistant.services.localization import message
from whatsapp_assistant.services.outbox import now_utc, utc
from whatsapp_assistant.services.usage import guarded_call


def normalize_alias(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def linked_owner(session, inbound):
    return session.scalar(
        select(User)
        .join(
            WhatsAppIdentity,
            (
                (WhatsAppIdentity.business_id == User.business_id)
                & (WhatsAppIdentity.user_id == User.id)
            ),
        )
        .where(
            User.business_id == inbound.business_id,
            User.active.is_(True),
            User.role == "owner",
            WhatsAppIdentity.channel_id == inbound.channel_id,
            WhatsAppIdentity.wa_id == inbound.sender,
        )
    )


def conversation_for(session, inbound):
    return session.scalar(
        select(AssistantConversation)
        .where(
            AssistantConversation.business_id == inbound.business_id,
            AssistantConversation.channel_id == inbound.channel_id,
            AssistantConversation.sender == inbound.sender,
        )
        .execution_options(populate_existing=True)
    )


def prepare_understanding(
    factory,
    business_id,
    inbound_id,
    settings,
    transcription=None,
    *,
    provider_factory=understanding_provider,
):
    """Provider I/O occurs outside the domain transaction and its business lock."""
    with factory() as session:
        inbound = session.get(WhatsAppInbound, inbound_id)
        assert inbound.business_id == business_id
        owner = linked_owner(session, inbound)
        conversation = conversation_for(session, inbound)
        context = (
            dict(conversation.context)
            if conversation and (utc(conversation.updated_at) > now_utc() - timedelta(hours=24))
            else {}
        )
        language = conversation.language if conversation else "en"
        text = transcription.text if transcription else inbound.text or ""
        command = inbound.interactive_id or text
        kind = inbound.kind
        business_currency = session.get(Business, business_id).currency

    def prepared(error=None, extraction=None):
        return {"text": text, "language": language, "error": error, "extraction": extraction}

    if (
        re.fullmatch(r"(?:confirm|cancel)[: ][a-f0-9]{32}", command.strip(), re.I)
        and kind != "audio"
    ):
        return prepared("canonical_confirmation")
    if owner is None:
        return prepared("owner")
    # Authoritative context is loaded from the authenticated owner/channel's tenant,
    # after authorization, never from message text or stored model output.
    context["business_currency"] = business_currency
    if kind == "audio":
        if transcription and transcription.language in {"ur", "hi"}:
            language = transcription.language
        if transcription is None or transcription.needs_clarification(
            settings.stt_language_probability_min, allow_code_switching=True
        ):
            return prepared("unclear")
    provider = provider_factory(settings)
    try:
        data = guarded_call(
            factory,
            business_id,
            settings,
            f"extract:{inbound_id}",
            "extraction",
            provider.provider,
            provider.model,
            settings.extraction_reserve_usd,
            {"text": text, "context": context},
            lambda: provider.extract(text, context).model_dump(mode="json"),
        )
        extraction = BusinessExtraction.model_validate(data)
        if not conversation or not context:
            language = extraction.language if extraction.language != "unknown" else language
        if transcription and transcription.language in {"ur", "hi"}:
            language = transcription.language
        return prepared(extraction=extraction)
    except (ProviderError, ValidationError):
        return prepared("unclear")
    finally:
        provider.close()


def resolve_product(session, business_id, name):
    if not name:
        return None
    value = normalize_alias(name)
    product = session.scalar(
        select(Product).where(
            Product.business_id == business_id,
            Product.active.is_(True),
            func.lower(Product.sku) == value,
        )
    )
    if product:
        return product
    alias = session.scalar(
        select(ProductAlias).where(
            ProductAlias.business_id == business_id, ProductAlias.alias == value
        )
    )
    matches = session.scalars(
        select(Product).where(
            Product.business_id == business_id,
            Product.active.is_(True),
            func.lower(Product.name) == value,
        )
    ).all()
    if alias:
        target = session.scalar(
            select(Product).where(
                Product.business_id == business_id,
                Product.id == alias.product_id,
                Product.active.is_(True),
            )
        )
        if target:
            matches.append(target)
    unique = {item.id: item for item in matches}
    return next(iter(unique.values())) if len(unique) == 1 else None


def resolve_party(session, model, business_id, name, *, active=True):
    if not name:
        return None
    statement = select(model).where(
        model.business_id == business_id,
        or_(
            func.lower(model.code) == normalize_alias(name),
            func.lower(model.name) == normalize_alias(name),
        ),
    )
    if active:
        statement = statement.where(model.active.is_(True))
    rows = session.scalars(statement).all()
    return rows[0] if len(rows) == 1 else None


def merge_context(context, extraction):
    result = dict(context)
    if (
        context.get("operation")
        and extraction.operation
        and context["operation"] != extraction.operation
    ):
        result = {}
    for key, value in extraction.model_dump(mode="json").items():
        if value is None or value == [] or key in {"certainty", "language"}:
            continue
        if key == "payment_type" and value == "unknown":
            continue
        if key == "lines" and len(value) == 1 and len(result.get("lines", [])) == 1:
            value = [{**result["lines"][0], **{k: v for k, v in value[0].items() if v is not None}}]
        result[key] = value
    return result


def apply_business_facts(session, user, inbound, conversation, extraction, *, utterance=None):
    context = merge_context(conversation.context, extraction)
    context.setdefault("request_id", str(inbound.id))
    language = conversation.language
    business = session.get(Business, inbound.business_id)
    evidence = currency_evidence(
        utterance if utterance is not None else inbound.text or "",
        business.currency,
        extraction.currency,
    )
    context["currency"] = business.currency
    context["currency_evidence"] = evidence
    if evidence["explicit_currencies"]:
        context["currency_conflict"] = evidence["conflict"]

    def ask(field):
        context["awaiting"] = field
        conversation.context = context
        return message(field, language), "clarification"

    if extraction.certainty == "uncertain":
        return message("unclear", language), "clarification"
    operation = context.get("operation")
    if operation is None:
        return ask("describe")
    if context.get("currency_conflict"):
        return ask("currency")
    lines, products = [], []
    if operation in {"sale", "purchase", "stock_report"}:
        if not context.get("lines"):
            return ask("product")
        for item in context["lines"]:
            product = resolve_product(session, user.business_id, item.get("product"))
            if product is None:
                return ask("product")
            products.append(product)
            if operation != "stock_report":
                if (
                    not item.get("quantity")
                    or Decimal(item["quantity"]) <= 0
                    or not item.get("unit")
                ):
                    return ask("quantity")
                if canonical_unit(item["unit"]) != canonical_unit(product.unit):
                    return ask("unit")
                if item.get("unit_price") is None:
                    return ask("unit_price")
                lines.append(
                    {
                        "product_id": product.id,
                        "quantity": item["quantity"],
                        "unit_price": item["unit_price"],
                    }
                )
        context["canonical_lines"] = [
            {"product": product.name, "sku": product.sku, "unit": product.unit}
            for product in products
        ]
        if operation == "stock_report":
            label = {"ur": "موجودہ اسٹاک", "hi": "वर्तमान स्टॉक"}.get(language, "Current stock")
            reply = (
                label + "\n" + "\n".join(f"{p.name}: {p.stock_quantity} {p.unit}" for p in products)
            )
            conversation.state, conversation.context = "closed", {}
            return reply, "stock_report"
    if operation in {"sale", "purchase"}:
        total = finance.money(
            sum(
                (
                    finance.money(Decimal(row["quantity"]) * Decimal(row["unit_price"]))
                    for row in lines
                ),
                Decimal("0"),
            )
        )
        if context.get("total") is not None and Decimal(context["total"]) != total:
            return ask("total")
        if context.get("payment_type", "unknown") == "unknown":
            return ask("payment")
    else:
        if context.get("amount") is None or Decimal(context["amount"]) <= 0:
            return ask("amount")
        total = finance.money(Decimal(context["amount"]))
        if operation == "expense" and not context.get("description"):
            return ask("description")
    cash = context.get("payment_type") == "cash"
    paid = total if cash else Decimal("0")
    if context.get("payment_type") == "partial":
        if context.get("amount_paid") is None:
            return ask("amount_paid")
        paid = Decimal(context["amount_paid"])
    customer = supplier = None
    if operation in {"sale", "customer_payment"}:
        customer = resolve_party(
            session, Customer, user.business_id, context.get("customer"), active=operation == "sale"
        )
        if customer is None and operation == "sale" and cash and not context.get("customer"):
            customer = session.scalar(
                select(Customer).where(
                    Customer.business_id == user.business_id,
                    Customer.code == "WALK-IN",
                    Customer.active.is_(True),
                )
            )
            if customer is None:
                existing = session.scalar(
                    select(Customer).where(
                        Customer.business_id == user.business_id, Customer.code == "WALK-IN"
                    )
                )
                if existing is not None:
                    return ask("customer")
                customer = Customer(
                    business_id=user.business_id, code="WALK-IN", name="Walk-in cash customer"
                )
                session.add(customer)
                session.flush()
        if customer is None:
            return ask("customer")
    if operation in {"purchase", "supplier_payment"}:
        supplier = resolve_party(
            session,
            Supplier,
            user.business_id,
            context.get("supplier"),
            active=operation == "purchase",
        )
        if supplier is None:
            return ask("supplier")
    payload = DocumentInput(
        kind=operation,
        reference="WA-" + context["request_id"].replace("-", ""),
        description=context.get("description") or "WhatsApp reviewed transaction",
        lines=lines,
        customer_id=customer.id if customer else None,
        supplier_id=supplier.id if supplier else None,
        amount=None if lines else str(total),
        paid_amount=str(paid) if lines else "0",
    )
    document = finance.create_draft(session, user, payload, f"assistant:{context['request_id']}")
    conversation.document_id, conversation.state, conversation.context = (
        document.id,
        "review",
        context,
    )
    request_confirmation(
        session,
        user,
        inbound.channel_id,
        document.id,
        f"assistant:{context['request_id']}",
        language=language,
    )
    return f"{total} {business.currency}. " + message("review", language), "draft_created"


def handle_business_message(session, inbound, prepared, confirmation_reply=None):
    language = prepared["language"]
    user = linked_owner(session, inbound)
    if user is None:
        return message("owner", language), language
    conversation = conversation_for(session, inbound)
    if conversation is None:
        conversation = AssistantConversation(
            business_id=inbound.business_id,
            channel_id=inbound.channel_id,
            sender=inbound.sender,
            language=language,
        )
        session.add(conversation)
        session.flush()
    previous = session.scalar(
        select(AssistantTurn).where(
            AssistantTurn.inbound_id == inbound.id, AssistantTurn.business_id == inbound.business_id
        )
    )
    if previous:
        return previous.reply, conversation.language
    extraction = prepared.get("extraction")
    if confirmation_reply is not None:
        reply, decision = confirmation_reply, "confirmation"
        if "already handled" in reply:
            reply = message("repeat", conversation.language)
        elif reply.endswith("posted successfully."):
            reply = message("posted", conversation.language)
        elif reply.endswith("cancelled successfully."):
            reply = message("cancelled", conversation.language)
        elif conversation.language != "en":
            reply = message("failed", conversation.language)
        if conversation.document_id:
            document = session.get(FinancialDocument, conversation.document_id)
            if document.status != "draft":
                conversation.state, conversation.context = "closed", {}
    elif prepared["error"]:
        reply, decision = message("unclear", language), "clarification"
    elif conversation.state == "review":
        reply, decision = message("pending", conversation.language), "awaiting_confirmation"
    else:
        if conversation.state == "closed" or utc(conversation.updated_at) < now_utc() - timedelta(
            hours=24
        ):
            conversation.context, conversation.document_id = {}, None
        conversation.language, conversation.state = language, "collecting"
        try:
            with session.begin_nested():
                reply, decision = apply_business_facts(
                    session, user, inbound, conversation, extraction, utterance=prepared["text"]
                )
        except (DomainError, ValidationError):
            reply, decision = message("failed", language), "rejected"
    conversation.updated_at = now_utc()
    session.add(
        AssistantTurn(
            business_id=inbound.business_id,
            conversation_id=conversation.id,
            inbound_id=inbound.id,
            utterance=prepared["text"],
            extraction=extraction.model_dump(mode="json") if extraction else None,
            decision=decision,
            reply=reply,
        )
    )
    session.flush()
    return reply, conversation.language
