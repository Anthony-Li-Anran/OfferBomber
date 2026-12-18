"""Application pipeline, mailbox presets, credentials, and IMAP/SMTP services."""

from __future__ import annotations

from .email_presets import PRESETS, EmailPreset, preset_for_address, preset_status
from .email_provider import (
    AttachmentUnavailable,
    AuthConfig,
    BaseEmailProvider,
    CredentialStore,
    DeliveryUncertain,
    EmailAddress,
    EmailMessageDTO,
    EmailProvider,
    ImapSmtpProvider,
    IncomingConfig,
    OutgoingConfig,
    PreparedMessage,
    ProviderUnavailable,
    RecipientNotVerified,
    SentMessage,
    SyncCursor,
    is_valid_email,
    validate_pdf,
)
from .email_service import EmailService
from .pipeline import ApplicationPipeline

__all__ = [
    "PRESETS",
    "ApplicationPipeline",
    "AttachmentUnavailable",
    "AuthConfig",
    "BaseEmailProvider",
    "CredentialStore",
    "DeliveryUncertain",
    "EmailAddress",
    "EmailMessageDTO",
    "EmailPreset",
    "EmailProvider",
    "EmailService",
    "ImapSmtpProvider",
    "IncomingConfig",
    "OutgoingConfig",
    "PreparedMessage",
    "ProviderUnavailable",
    "RecipientNotVerified",
    "SentMessage",
    "SyncCursor",
    "is_valid_email",
    "preset_for_address",
    "preset_status",
    "validate_pdf",
]
