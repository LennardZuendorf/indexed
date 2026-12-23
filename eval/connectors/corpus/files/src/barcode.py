"""SSCC-18 barcodes for pallets."""


class ChecksumError(ValueError):
    """The last digit does not match the digits before it."""


def check_digit(payload: str) -> int:
    """GS1 modulo 10: weights alternate 3 and 1 from the right."""
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(payload)))
    return (10 - total % 10) % 10


def parse_sscc(code: str) -> str:
    """Strip the (00) application identifier and verify the final digit."""
    digits = code.replace("(00)", "").strip()
    if len(digits) != 18:
        raise ValueError("an SSCC has 18 digits")
    if check_digit(digits[:-1]) != int(digits[-1]):
        raise ChecksumError(digits)
    return digits
