import asyncio
import hashlib
import hmac
import html
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from fastapi import HTTPException, status

from app.config import settings
from app.notifications.otp_manager.nox_provider import OTP_EXPIRES_IN_SECONDS, OtpSendResult

LOGO_PATH = Path(__file__).resolve().parents[2] / "assets" / "brand" / "logo.png"
LOGO_CID = "palajaba-logo@palajaba.com"
EMAIL_OTP_PREFIX = "pljemail"
OTP_CODE_DIGITS = 6
BRAND_NAME = "Pa' La Jaba"


def _from_address() -> str:
    return settings.otp_smtp_from.strip() or settings.otp_smtp_username.strip()


def smtp_configured() -> bool:
    return bool(settings.otp_smtp_host.strip() and _from_address())


def is_email_otp_hash(otp_hash: str) -> bool:
    return str(otp_hash or "").startswith(f"{EMAIL_OTP_PREFIX}.")


def _logo_bytes() -> bytes | None:
    try:
        data = LOGO_PATH.read_bytes()
    except OSError:
        return None
    return data or None


def _sign(expires_unix: int, code: str) -> str:
    payload = f"{expires_unix}:{code}".encode()
    return hmac.new(settings.secret_key.encode(), payload, hashlib.sha256).hexdigest()


def _issue_token(code: str, expires_at: datetime) -> str:
    expires_unix = int(expires_at.timestamp())
    return f"{EMAIL_OTP_PREFIX}.{expires_unix}.{_sign(expires_unix, code)}"


def verify_email_otp(*, otp_hash: str, code: str) -> None:
    parts = str(otp_hash or "").split(".")
    normalized = "".join(ch for ch in str(code or "") if ch.isdigit())
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="El código no es válido.",
    )
    if len(parts) != 3 or parts[0] != EMAIL_OTP_PREFIX or len(normalized) != OTP_CODE_DIGITS:
        raise invalid
    try:
        expires_unix = int(parts[1])
    except ValueError as exc:
        raise invalid from exc
    if datetime.now(timezone.utc).timestamp() > expires_unix:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="El código expiró. Pide uno nuevo.",
        )
    expected = _sign(expires_unix, normalized)
    if not hmac.compare_digest(parts[2], expected):
        raise invalid


def _branded_html(*, kicker: str, title: str, body: str, code: str | None, has_logo: bool) -> str:
    logo = ""
    if has_logo:
        logo = (
            '<img src="cid:'
            + LOGO_CID
            + '" alt="Pa\' La Jaba" width="220" '
            + 'style="display:block;margin:0 auto 8px;border:0;outline:none;width:220px;max-width:78%;height:auto;" />'
        )
    else:
        logo = (
            '<p style="margin:0 0 8px;font-family:Georgia,\'Times New Roman\',serif;'
            'font-size:28px;line-height:1.1;color:#59802c;text-align:center;">Pa\' La Jaba</p>'
        )
    code_block = ""
    if code:
        safe_code = html.escape(code)
        code_block = f"""\
                <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:22px 0 8px;">
                  <tr>
                    <td align="center" style="background:#fdfbf2;border:1px solid #e7e1c8;border-radius:16px;padding:18px 12px;">
                      <p style="margin:0;font-family:'Courier New',Courier,monospace;font-size:34px;line-height:1;letter-spacing:8px;font-weight:bold;color:#59802c;">{safe_code}</p>
                    </td>
                  </tr>
                </table>
"""
    site = html.escape(settings.public_site_url or "https://palajaba.com")
    return f"""\
<!DOCTYPE html>
<html lang="es">
  <body style="margin:0;padding:0;background:#fdfbf2;">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#fdfbf2;padding:32px 16px;">
      <tr>
        <td align="center">
          <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:460px;background:#ffffff;border:1px solid #e7e1c8;border-radius:24px;overflow:hidden;">
            <tr>
              <td style="padding:28px 28px 8px;text-align:center;">
                {logo}
              </td>
            </tr>
            <tr>
              <td style="height:6px;background:#f5c71a;font-size:0;line-height:0;">&nbsp;</td>
            </tr>
            <tr>
              <td style="padding:26px 28px 28px;">
                <p style="margin:0 0 6px;font-family:Georgia,'Times New Roman',serif;font-size:13px;line-height:1.4;letter-spacing:0.04em;color:#7b4c38;">{html.escape(kicker)}</p>
                <p style="margin:0 0 12px;font-family:Georgia,'Times New Roman',serif;font-size:22px;line-height:1.25;color:#59802c;">{html.escape(title)}</p>
                <p style="margin:0;font-family:Georgia,'Times New Roman',serif;font-size:15px;line-height:1.55;color:#3d3428;">{html.escape(body)}</p>
{code_block}
              </td>
            </tr>
            <tr>
              <td style="padding:0 28px 22px;">
                <p style="margin:0;font-family:Georgia,'Times New Roman',serif;font-size:12px;line-height:1.4;color:#7b4c38;">{BRAND_NAME} · {site}</p>
              </td>
            </tr>
          </table>
        </td>
      </tr>
    </table>
  </body>
</html>
"""


def _deliver(recipient: str, subject: str, text: str, html_body: str) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = formataddr((BRAND_NAME, _from_address()))
    message["To"] = recipient
    message.set_content(text)
    message.add_alternative(html_body, subtype="html")

    logo = _logo_bytes()
    if logo and f"cid:{LOGO_CID}" in html_body:
        html_part = message.get_payload()[-1]
        html_part.add_related(
            logo,
            maintype="image",
            subtype="png",
            cid=f"<{LOGO_CID}>",
            filename="logo.png",
        )

    host = settings.otp_smtp_host.strip()
    port = settings.otp_smtp_port
    username = settings.otp_smtp_username.strip()
    password = settings.otp_smtp_password
    if settings.otp_smtp_use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
        return

    with smtplib.SMTP(host, port, timeout=20) as smtp:
        if settings.otp_smtp_starttls:
            smtp.starttls()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def _require_recipient(email: str) -> str:
    recipient = str(email or "").strip()
    if "@" not in recipient or recipient.startswith("@") or recipient.endswith("@"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Escribe un correo válido.",
        )
    if not smtp_configured():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="El correo SMTP no está configurado.",
        )
    return recipient


async def send_email_otp(email: str) -> OtpSendResult:
    recipient = _require_recipient(email)
    code = f"{secrets.randbelow(10**OTP_CODE_DIGITS):0{OTP_CODE_DIGITS}d}"
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=OTP_EXPIRES_IN_SECONDS)
    minutes = max(1, OTP_EXPIRES_IN_SECONDS // 60)
    has_logo = _logo_bytes() is not None
    text = (
        f"Tu código de verificación de {BRAND_NAME} es {code}.\n"
        f"Caduca en {minutes} minutos.\n"
        "Si no pediste este código, ignora este mensaje.\n"
    )
    html_body = _branded_html(
        kicker=BRAND_NAME,
        title="Tu código de verificación",
        body=(
            f"Úsalo para continuar. Caduca en {minutes} minutos. "
            "Si no pediste este código, puedes ignorar este mensaje."
        ),
        code=code,
        has_logo=has_logo,
    )
    try:
        await asyncio.to_thread(
            _deliver,
            recipient,
            f"Tu código de {BRAND_NAME}",
            text,
            html_body,
        )
    except (OSError, smtplib.SMTPException) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No pudimos enviar el código de verificación.",
        ) from exc
    return OtpSendResult(
        hash=_issue_token(code, expires_at),
        expires_at=expires_at.isoformat(),
        message="Te enviamos un código a tu correo.",
    )


async def send_test_email(email: str) -> None:
    recipient = _require_recipient(email)
    has_logo = _logo_bytes() is not None
    try:
        await asyncio.to_thread(
            _deliver,
            recipient,
            f"Prueba de correo de {BRAND_NAME}",
            f"El envío SMTP funciona. Este mensaje de prueba llegó a {recipient}.\n",
            _branded_html(
                kicker="Prueba de correo",
                title="El envío SMTP funciona.",
                body=f"Este mensaje de prueba llegó a {recipient}.",
                code=None,
                has_logo=has_logo,
            ),
        )
    except (OSError, smtplib.SMTPException) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No pudimos enviar el correo de prueba.",
        ) from exc
