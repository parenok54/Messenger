from pydantic import BaseModel, Field, field_validator
from datetime import datetime
from typing import Literal, Optional
import uuid
from app.models.message import MessageType
from app.schemas.user import UserPublic


MAX_MESSAGE_LENGTH = 4096
MAX_EMOJI_LENGTH = 16


def _clean_content(value: str) -> str:
    value = (value or "").strip()
    if not value:
        raise ValueError("Сообщение не может быть пустым")
    if len(value) > MAX_MESSAGE_LENGTH:
        raise ValueError(f"Сообщение длиннее {MAX_MESSAGE_LENGTH} символов")
    return value


class MessageCreate(BaseModel):
    content: str
    # Через этот эндпоинт — только текст. Медиа отправляются через /upload,
    # а "system"-сообщения клиент создавать не может (иначе их можно подделать).
    type: Literal[MessageType.text] = MessageType.text
    reply_to_id: Optional[uuid.UUID] = None

    _check_content = field_validator("content")(lambda cls, v: _clean_content(v))


class MessageUpdate(BaseModel):
    content: str

    _check_content = field_validator("content")(lambda cls, v: _clean_content(v))


class MessageReplyOut(BaseModel):
    id: uuid.UUID
    sender: Optional[UserPublic] = None
    content: Optional[str] = None
    type: MessageType = MessageType.text
    file_name: Optional[str] = None
    is_deleted: bool = False

    model_config = {"from_attributes": True}


class ReactionOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    user_id: uuid.UUID
    emoji: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ReactionToggle(BaseModel):
    emoji: str = Field(..., min_length=1, max_length=MAX_EMOJI_LENGTH)


class MessageOut(BaseModel):
    id: uuid.UUID
    chat_id: uuid.UUID
    sender: Optional[UserPublic]
    content: Optional[str]
    type: MessageType
    file_url: Optional[str]
    file_name: Optional[str]
    file_size: Optional[int]
    reply_to_id: Optional[uuid.UUID]
    reply_to: Optional[MessageReplyOut] = None
    reactions: list[ReactionOut] = []
    is_edited: bool
    is_deleted: bool
    created_at: datetime
    edited_at: Optional[datetime]

    model_config = {"from_attributes": True}


class MessagePage(BaseModel):
    items: list[MessageOut]
    total: int
    has_more: bool
