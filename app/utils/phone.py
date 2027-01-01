import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat

PHONE_PREFIX = "+53"
PHONE_REGION = "CU"
INVALID_PHONE_MESSAGE = "El teléfono no es válido."


def phone_display(digits: str) -> str:
    return f"{PHONE_PREFIX}{digits}"


def _digits_only(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def extract_phone_digits(value: str) -> str:
    digits = _digits_only(value)
    if digits.startswith("53") and len(digits) == 10:
        digits = digits[2:]
    return digits


def _parse_phone(value: str, *, default_region: str | None):
    raw = str(value or "").strip()
    if not raw:
        raise ValueError(INVALID_PHONE_MESSAGE)
    try:
        parsed = phonenumbers.parse(raw, default_region)
    except NumberParseException as exc:
        raise ValueError(INVALID_PHONE_MESSAGE) from exc
    if not phonenumbers.is_valid_number(parsed):
        raise ValueError(INVALID_PHONE_MESSAGE)
    return parsed


def is_valid_cuban_phone(value: str | None) -> bool:
    try:
        parsed = _parse_phone(str(value or ""), default_region=PHONE_REGION)
    except ValueError:
        return False
    return parsed.country_code == 53


def normalize_phone_digits(value: str) -> str:
    parsed = _parse_phone(value, default_region=PHONE_REGION)
    if parsed.country_code != 53:
        raise ValueError(INVALID_PHONE_MESSAGE)
    national = str(parsed.national_number)
    if len(national) != 8:
        raise ValueError("El teléfono debe tener 8 dígitos.")
    return national


def to_e164(value: str | None) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = _parse_phone(raw, default_region=PHONE_REGION)
    except ValueError:
        digits = _digits_only(raw)
        if not digits:
            return ""
        if raw.startswith("+"):
            return f"+{digits}"
        if digits.startswith("53") and len(digits) >= 10:
            return f"+{digits}"
        if len(digits) == 8:
            return f"{PHONE_PREFIX}{digits}"
        return f"+{digits}"
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def can_send_sms(phone: str | None) -> bool:
    return is_valid_cuban_phone(phone)


def normalize_admin_phone(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    parsed = _parse_phone(raw, default_region=PHONE_REGION if not raw.startswith("+") else None)
    return phonenumbers.format_number(parsed, PhoneNumberFormat.E164)


def normalize_contact_phone(value: str) -> str:
    return normalize_phone_digits(value)
