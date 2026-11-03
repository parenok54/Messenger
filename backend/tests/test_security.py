"""Тесты исправлений безопасности, которые не требуют БД и Redis."""
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import SAFE_FILE_EXTENSIONS, ensure_secret_key_is_safe, settings
from app.core.storage import _extension_for, detect_image_type, sanitize_filename
from app.models.chat import ChatType, MemberRole
from app.schemas.chat import ChatCreate, ChatRoleCreate
from app.schemas.message import MessageCreate, MessageUpdate, ReactionToggle
from app.services.auth_service import normalize_username
from app.services.chat_service import can_delete_others_messages, can_pin_messages, can_post_messages, has_permission


# ─── SECRET_KEY ──────────────────────────────────────────────────────────────

def test_short_secret_key_rejected_in_production():
    with pytest.raises(RuntimeError):
        ensure_secret_key_is_safe("x" * 16, debug=False)


def test_debug_is_off_by_default():
    from app.core.config import Settings

    assert Settings.model_fields["DEBUG"].default is False


# ─── Загрузки ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("filename", ["x.xhtml", "x.xml", "x.svgz", "x.shtml", "x.html", "x.hta", "x.php"])
def test_dangerous_extension_from_filename_never_used(filename):
    assert _extension_for("application/x-unknown", filename) == "bin"


def test_safe_extension_from_filename_kept():
    assert _extension_for("application/x-unknown", "report.pdf") == "pdf"


def test_safe_extensions_contain_nothing_executable():
    assert not SAFE_FILE_EXTENSIONS & {"html", "htm", "xhtml", "xml", "svg", "svgz", "js", "php"}


@pytest.mark.parametrize("content_type", ["text/xml", "application/xml", "application/xhtml+xml", "image/svg+xml"])
def test_markup_content_types_blocked(content_type):
    assert not settings.is_allowed_message_content_type(content_type, "file.txt")


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\doc.pdf", "doc.pdf"),
        ("a\x00b\r\nc.txt", "abc.txt"),
        ("", "file"),
        ("..", "file"),
    ],
)
def test_sanitize_filename(raw, expected):
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_truncates_and_keeps_extension():
    name = sanitize_filename("a" * 400 + ".pdf")
    assert len(name) == 255 and name.endswith(".pdf")


def test_detect_image_type():
    assert detect_image_type(b"\x89PNG\r\n\x1a\n....") == "image/png"
    assert detect_image_type(b"\xff\xd8\xff\xe0....") == "image/jpeg"
    assert detect_image_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert detect_image_type(b"<svg onload=alert(1)>") is None
    assert detect_image_type(b"<html><script>") is None


# ─── Схемы ───────────────────────────────────────────────────────────────────

def test_message_type_cannot_be_spoofed():
    with pytest.raises(ValidationError):
        MessageCreate(content="hi", type="system")


@pytest.mark.parametrize("content", ["", "   ", "x" * 4097])
def test_message_content_validated(content):
    with pytest.raises(ValidationError):
        MessageCreate(content=content)
    with pytest.raises(ValidationError):
        MessageUpdate(content=content)


def test_message_content_stripped():
    assert MessageCreate(content="  hi  ").content == "hi"


def test_reaction_length_limited():
    with pytest.raises(ValidationError):
        ReactionToggle(emoji="x" * 17)


def test_chat_limits():
    with pytest.raises(ValidationError):
        ChatCreate(type="group", title="x" * 129)
    with pytest.raises(ValidationError):
        ChatRoleCreate(name="r", color="red; background:url(x)")


@pytest.mark.parametrize("raw,expected", [("Alex_01", "alex_01"), ("@bob", "bob")])
def test_username_normalized(raw, expected):
    assert normalize_username(raw) == expected


@pytest.mark.parametrize("raw", ["ab", "1abc", "a b c", "a@b.com", "x" * 33, "имя"])
def test_username_rejected(raw):
    with pytest.raises(HTTPException):
        normalize_username(raw)


# ─── Права в чатах ───────────────────────────────────────────────────────────

_PERMS = ("can_manage_roles", "can_manage_members", "can_delete_messages", "can_pin_messages", "can_change_info")


def _member(role=MemberRole.member, custom_role=None, **flags):
    data = {p: False for p in _PERMS}
    data["can_post_messages"] = True
    data.update(flags)
    return SimpleNamespace(role=role, custom_role=custom_role, user_id=uuid.uuid4(), **data)


def _role(**flags):
    data = {p: False for p in _PERMS}
    data["can_post_messages"] = True
    data.update(flags)
    return SimpleNamespace(**data)


def _chat(chat_type):
    return SimpleNamespace(type=chat_type)


def test_channel_only_admins_post():
    channel = _chat(ChatType.channel)
    assert not can_post_messages(_member(), channel)
    assert not can_post_messages(_member(custom_role=_role()), channel)
    assert can_post_messages(_member(MemberRole.admin), channel)
    assert can_post_messages(_member(MemberRole.owner), channel)


def test_group_mute():
    group = _chat(ChatType.group)
    assert can_post_messages(_member(), group)
    assert not can_post_messages(_member(can_post_messages=False), group)
    assert not can_post_messages(_member(custom_role=_role(can_post_messages=False)), group)
    assert can_post_messages(_member(MemberRole.owner, can_post_messages=False), group)


def test_pin_requires_permission_in_groups():
    group = _chat(ChatType.group)
    assert not can_pin_messages(_member(), group)
    assert can_pin_messages(_member(can_pin_messages=True), group)
    assert can_pin_messages(_member(MemberRole.admin), group)
    assert can_pin_messages(_member(), _chat(ChatType.private))


def test_delete_others_messages():
    group = _chat(ChatType.group)
    assert not can_delete_others_messages(_member(), group)
    assert can_delete_others_messages(_member(MemberRole.admin), group)
    assert not can_delete_others_messages(_member(MemberRole.owner), _chat(ChatType.private))


def test_admin_has_no_role_management_by_default():
    assert not has_permission(_member(MemberRole.admin), "can_manage_roles")
    assert has_permission(_member(custom_role=_role(can_manage_roles=True)), "can_manage_roles")
