from pydantic import BaseModel, Field
from datetime import datetime
from typing import Optional
import uuid
from app.schemas.user import UserPublic
from app.models.chat import ChatType, MemberRole


MAX_MEMBERS_ON_CREATE = 200
_COLOR_PATTERN = r"^#[0-9a-fA-F]{3,8}$"


class ChatCreate(BaseModel):
    type: ChatType = ChatType.private
    title: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = Field(None, max_length=500)
    member_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_MEMBERS_ON_CREATE)


class ChatUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=128)
    description: Optional[str] = Field(None, max_length=500)


class ChatRoleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    color: Optional[str] = Field("#2AABEE", pattern=_COLOR_PATTERN)
    can_manage_roles: bool = False
    can_manage_members: bool = False
    can_delete_messages: bool = False
    can_pin_messages: bool = False
    can_change_info: bool = False
    can_post_messages: bool = True
    position: Optional[int] = Field(0, ge=0, le=10_000)


class ChatRoleUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=64)
    color: Optional[str] = Field(None, pattern=_COLOR_PATTERN)
    can_manage_roles: Optional[bool] = None
    can_manage_members: Optional[bool] = None
    can_delete_messages: Optional[bool] = None
    can_pin_messages: Optional[bool] = None
    can_change_info: Optional[bool] = None
    can_post_messages: Optional[bool] = None
    position: Optional[int] = Field(None, ge=0, le=10_000)


class ChatRoleOut(BaseModel):
    id: uuid.UUID
    chat_id: uuid.UUID
    name: str
    color: Optional[str] = "#2AABEE"
    can_manage_roles: bool
    can_manage_members: bool
    can_delete_messages: bool
    can_pin_messages: bool
    can_change_info: bool
    can_post_messages: bool
    position: int
    created_at: datetime

    model_config = {"from_attributes": True}


class MemberRoleUpdate(BaseModel):
    role: Optional[MemberRole] = None
    custom_role_id: Optional[uuid.UUID] = None
    custom_title: Optional[str] = Field(None, max_length=64)
    can_manage_roles: Optional[bool] = None
    can_manage_members: Optional[bool] = None
    can_delete_messages: Optional[bool] = None
    can_pin_messages: Optional[bool] = None
    can_change_info: Optional[bool] = None
    can_post_messages: Optional[bool] = None


class ChatMemberOut(BaseModel):
    user: UserPublic
    role: MemberRole
    custom_role_id: Optional[uuid.UUID] = None
    custom_role: Optional[ChatRoleOut] = None
    custom_title: Optional[str] = None
    can_manage_roles: bool = False
    can_manage_members: bool = False
    can_delete_messages: bool = False
    can_pin_messages: bool = False
    can_change_info: bool = False
    can_post_messages: bool = True
    joined_at: datetime
    last_read_at: Optional[datetime] = None
    last_read_message_id: Optional[uuid.UUID] = None

    model_config = {"from_attributes": True}


class ChatOut(BaseModel):
    id: uuid.UUID
    type: ChatType
    title: Optional[str]
    description: Optional[str]
    avatar_url: Optional[str]
    created_at: datetime
    members: list[ChatMemberOut] = []
    roles: list[ChatRoleOut] = []
    last_message: Optional["MessageOut"] = None
    unread_count: int = 0
    pinned_message_id: Optional[uuid.UUID] = None
    pinned_message: Optional["MessageOut"] = None

    model_config = {"from_attributes": True}


# Импорт после определения ChatOut во избежание circular import
from app.schemas.message import MessageOut

ChatOut.model_rebuild()

