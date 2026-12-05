import re


def normalize_phone_number(phone: str) -> str:
    normalized = re.sub(r"\D", "", phone)
    if not 5 <= len(normalized) <= 40:
        raise ValueError("Phone number must contain between 5 and 40 digits.")
    return normalized
