"""Mobile numbers: one stored form, one shown form, one masked form."""
import re

PHONE_IN_TEXT = re.compile(r"(?<![\w])\+?\d[\d\s().-]{7,17}\d(?![\w])")
EMAIL_IN_TEXT = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def normalise(raw):
    """'090000 10000', '+91-9000010000', '9000010000' -> '+919000010000'. '' when it is not a phone number."""
    raw = str(raw or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") or raw.startswith("00"):
        digits = digits.removeprefix("00")
        if digits.startswith("910") and len(digits) == 13:  # +91 0 90000 10000
            digits = "91" + digits[3:]
        return f"+{digits}" if 8 <= len(digits) <= 15 else ""
    if len(digits) == 12 and digits.startswith("91"):
        return f"+{digits}"
    digits = digits.lstrip("0")
    return f"+91{digits}" if len(digits) == 10 else ""


def pretty(mobile):
    if re.fullmatch(r"\+91\d{10}", mobile or ""):
        return f"+91 {mobile[3:8]} {mobile[8:]}"
    return mobile or ""


def masked(mobile):
    if not mobile:
        return ""
    if re.fullmatch(r"\+91\d{10}", mobile):
        return f"+91 ••••• ••{mobile[-3:]}"
    return f"{mobile[:3]} ••••• {mobile[-3:]}"


def masked_email(email):
    if "@" not in (email or ""):
        return email or ""
    name, domain = email.split("@", 1)
    return f"{name[:1]}•••@{domain}"


def mask_text(text):
    """Hide numbers and emails that people typed into messages and form answers."""
    text = str(text or "")

    def hide(match):
        digits = re.sub(r"\D", "", match.group())
        return f"•••••••{digits[-3:]}" if len(digits) >= 10 else match.group()

    return EMAIL_IN_TEXT.sub(lambda m: masked_email(m.group()), PHONE_IN_TEXT.sub(hide, text))


def find_in_text(text):
    """The first Indian mobile number typed in a message, or ''."""
    for match in PHONE_IN_TEXT.finditer(str(text or "")):
        number = normalise(match.group())
        if re.fullmatch(r"\+91[6-9]\d{9}", number):
            return number
    return ""
