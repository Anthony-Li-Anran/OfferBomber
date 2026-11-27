"""Verified-by-source email provider presets.

A preset is a convenience, never a claim that the user's account is already
configured. Every preset records the source used to confirm its settings so the
CLI can tell the user what still needs manual confirmation.
"""

from __future__ import annotations

from dataclasses import dataclass

from .email_provider import AuthConfig, IncomingConfig, OutgoingConfig

QQ_SOURCE = "https://help.mail.qq.com/detail/0/1088"
NETEASE_SOURCE = "https://help.163.com/14/0807/16/A32EERJ100754J1M.html"
OUTLOOK_SOURCE = "https://support.microsoft.com/zh-cn/outlook/pop-imap-and-smtp-settings-for-outlook-com"
CMCC_SOURCE = "https://help.mail.10086.cn/statichtml/1/Content/858.html"
TELECOM_SOURCE = "https://help.189.cn/client/client.html"


@dataclass(frozen=True)
class EmailPreset:
    key: str
    label: str
    domains: tuple[str, ...]
    incoming: IncomingConfig
    outgoing: OutgoingConfig
    auth: AuthConfig
    verification: str
    source_url: str
    setup_note: str


PRESETS: dict[str, EmailPreset] = {
    "qq": EmailPreset(
        key="qq",
        label="QQ 邮箱",
        domains=("qq.com", "vip.qq.com", "foxmail.com"),
        incoming=IncomingConfig("imap", "imap.qq.com", 993, "ssl"),
        outgoing=OutgoingConfig("smtp", "smtp.qq.com", 465, "ssl"),
        auth=AuthConfig("app_password", "OFFERBOMBER_QQ_CREDENTIAL"),
        verification="provider_documented",
        source_url=QQ_SOURCE,
        setup_note="网页端设置 → 账号与安全 → 开启 IMAP/SMTP → 生成 16 位授权码；授权码不是 QQ 登录密码。",
    ),
    "163": EmailPreset(
        key="163",
        label="网易 163 邮箱",
        domains=("163.com",),
        incoming=IncomingConfig("imap", "imap.163.com", 993, "ssl"),
        outgoing=OutgoingConfig("smtp", "smtp.163.com", 465, "ssl"),
        auth=AuthConfig("app_password", "OFFERBOMBER_163_CREDENTIAL"),
        verification="provider_docs_partial",
        source_url=NETEASE_SOURCE,
        setup_note="网页端设置 → POP3/SMTP/IMAP → 开启 IMAP/SMTP → 获取客户端授权码；请同时核对当前账号的帮助页。",
    ),
    "126": EmailPreset(
        key="126",
        label="网易 126 邮箱",
        domains=("126.com",),
        incoming=IncomingConfig("imap", "imap.126.com", 993, "ssl"),
        outgoing=OutgoingConfig("smtp", "smtp.126.com", 465, "ssl"),
        auth=AuthConfig("app_password", "OFFERBOMBER_126_CREDENTIAL"),
        verification="provider_docs_partial",
        source_url="https://www.126.com/help/client_04.htm",
        setup_note="网页端开启客户端协议并获取授权码；官方帮助页以 POP/SMTP 为主，IMAP 参数请在账号设置中再次确认。",
    ),
    "outlook": EmailPreset(
        key="outlook",
        label="Outlook / Hotmail",
        domains=("outlook.com", "hotmail.com", "live.com"),
        incoming=IncomingConfig("imap", "outlook.office365.com", 993, "ssl"),
        outgoing=OutgoingConfig("smtp", "smtp-mail.outlook.com", 587, "starttls"),
        auth=AuthConfig("oauth2", "OFFERBOMBER_OUTLOOK_CREDENTIAL"),
        verification="provider_documented",
        source_url=OUTLOOK_SOURCE,
        setup_note="需在 Outlook 设置中开启 IMAP；Outlook.com 要求新式身份验证，不能直接使用账户密码。",
    ),
    "139": EmailPreset(
        key="139",
        label="中国移动 139 邮箱",
        domains=("139.com",),
        incoming=IncomingConfig("imap", "imap.139.com", 993, "ssl"),
        outgoing=OutgoingConfig("smtp", "smtp.139.com", 465, "ssl"),
        auth=AuthConfig("app_password", "OFFERBOMBER_139_CREDENTIAL"),
        verification="provider_documented",
        source_url=CMCC_SOURCE,
        setup_note="网页端开启 IMAP/SMTP 服务；开启二次验证后第三方客户端使用授权码登录。",
    ),
    "189": EmailPreset(
        key="189",
        label="中国电信 189 邮箱",
        domains=("189.cn",),
        incoming=IncomingConfig("imap", "imap.189.cn", 993, "ssl", sent_folder="Sent Messages"),
        outgoing=OutgoingConfig("smtp", "smtp.189.cn", 465, "ssl"),
        auth=AuthConfig("app_password", "OFFERBOMBER_189_CREDENTIAL"),
        verification="provider_docs_partial",
        source_url=TELECOM_SOURCE,
        setup_note="网页端开启 IMAP/POP3/SMTP 并生成客户端专用密码；IMAP 端口请在当前账号设置中确认。",
    ),
}


def preset_for_address(address: str) -> EmailPreset | None:
    domain = address.strip().lower().rsplit("@", 1)[-1]
    for preset in PRESETS.values():
        if domain in preset.domains:
            return preset
    return None


def preset_status() -> dict[str, str]:
    return {key: preset.verification for key, preset in PRESETS.items()}
