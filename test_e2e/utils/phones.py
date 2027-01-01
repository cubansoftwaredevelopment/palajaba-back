"""Números móviles cubanos válidos para fixtures."""


def cuban_mobile(seed: object) -> str:
    number = (int(str(seed), 16) % 9_000_000) + 1_000_000
    return f"5{number:07d}"


def cuban_mobile_from_int(value: int) -> str:
    return f"5{(int(value) % 9_000_000) + 1_000_000:07d}"
