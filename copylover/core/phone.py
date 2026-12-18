import re

_DIGITS = str.maketrans({
    **{chr(0x0660 + i): str(i) for i in range(10)},
    **{chr(0x06F0 + i): str(i) for i in range(10)},
})


def normalize_phone(raw) -> str | None:
    """'0912 123 4567', '+98 912…', '98912…', '۰۹۱۲…' -> '+989121234567'. None if it isn't a phone number."""
    if not raw:
        return None
    s = str(raw).translate(_DIGITS).strip()
    if re.fullmatch(r"\+?[0-9 ().-]+", s) is None:
        return None
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return None
    if not plus:
        if digits.startswith("00"):
            digits = digits[2:]
        elif digits.startswith("0") and len(digits) == 11:        # Iranian national format
            digits = "98" + digits[1:]
        elif len(digits) == 10 and digits.startswith("9"):        # 9121234567
            digits = "98" + digits
    if not 8 <= len(digits) <= 15:
        return None
    return "+" + digits
