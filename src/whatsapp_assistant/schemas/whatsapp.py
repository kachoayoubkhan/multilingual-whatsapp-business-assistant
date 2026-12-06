from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from whatsapp_assistant.schemas.business import Input, Output

WhatsAppNumber = Annotated[str, Field(pattern=r"^[1-9][0-9]{6,14}$")]
MetaID = Annotated[str, Field(pattern=r"^[0-9]{1,64}$")]


class ChannelInput(Input):
    phone_number_id: MetaID
    waba_id: MetaID


class ChannelOut(Output):
    id: UUID
    business_id: UUID
    phone_number_id: str
    waba_id: str
    integration_mode: Literal["mock", "real"]
    active: bool


class IdentityInput(Input):
    channel_id: UUID
    wa_id: WhatsAppNumber


class IdentityOut(Output):
    id: UUID
    channel_id: UUID
    user_id: UUID
    wa_id: str
