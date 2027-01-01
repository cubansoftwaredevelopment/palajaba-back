from __future__ import annotations

from functools import lru_cache
from pathlib import Path

INVALID_EMAIL_MESSAGE = "Por favor, introduzca una dirección de email válida."
_LIST_DIR = Path(__file__).resolve().parents[1] / "data" / "disposable_email"
_LIST_FILES = (
    _LIST_DIR / "domains.txt",
    _LIST_DIR / "disposable_email_blocklist.conf",
    _LIST_DIR / "custom_domains.txt",
)


def normalize_email_address(value: str) -> str:
    return str(value or "").strip().lower()


def email_domain(value: str) -> str:
    email = normalize_email_address(value)
    local, separator, domain = email.partition("@")
    if not separator or not local or "." not in domain or domain.startswith(".") or domain.endswith("."):
        return ""
    if ".." in domain or " " in email:
        return ""
    return domain


def is_email_format_valid(value: str) -> bool:
    return bool(email_domain(value))


@lru_cache(maxsize=1)
def disposable_email_domains() -> frozenset[str]:
    domains: set[str] = set()
    for path in _LIST_FILES:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            domain = line.strip().lower()
            if not domain or domain.startswith("#") or domain.startswith("//"):
                continue
            domains.add(domain)
    return frozenset(domains)


def is_disposable_email(value: str) -> bool:
    domain = email_domain(value)
    if not domain:
        return False
    blocked = disposable_email_domains()
    parts = domain.split(".")
    for index in range(len(parts) - 1):
        if ".".join(parts[index:]) in blocked:
            return True
    return False


def is_permanent_email(value: str) -> bool:
    return is_email_format_valid(value) and not is_disposable_email(value)


def normalize_permanent_email(value: str) -> str:
    email = normalize_email_address(value)
    if not is_permanent_email(email):
        raise ValueError(INVALID_EMAIL_MESSAGE)
    return email
