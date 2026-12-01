"""Normalize Excel/SQL phone numbers to E.164 and detect the country."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import phonenumbers

_DIGIT_KEY = re.compile(r"\D")

# English names already used in DimCustomer, plus ISO2 for filename/column hints.
REGION_TO_COUNTRY = {
    "DZ": "Algeria",
    "EG": "Egypt",
    "ET": "Ethiopia",
    "TN": "Tunisia",
    "MA": "Morocco",
    "LY": "Libya",
    "SD": "Sudan",
    "SS": "South Sudan",
    "NG": "Nigeria",
    "GH": "Ghana",
    "KE": "Kenya",
    "ZA": "South Africa",
    "SN": "Senegal",
    "CI": "Cote d'Ivoire",
    "CM": "Cameroon",
    "UG": "Uganda",
    "TZ": "Tanzania",
    "AO": "Angola",
    "MZ": "Mozambique",
    "RW": "Rwanda",
    "MR": "Mauritania",
    "ML": "Mali",
    "NE": "Niger",
    "TD": "Chad",
    "BF": "Burkina Faso",
    "GN": "Guinea",
    "SL": "Sierra Leone",
    "LR": "Liberia",
    "TG": "Togo",
    "BJ": "Benin",
    "GA": "Gabon",
    "CG": "Congo",
    "CD": "Democratic Republic of the Congo",
    "SO": "Somalia",
    "DJ": "Djibouti",
    "ER": "Eritrea",
    "GM": "Gambia",
    "GW": "Guinea-Bissau",
    "CV": "Cape Verde",
    "ST": "Sao Tome and Principe",
    "GQ": "Equatorial Guinea",
    "CF": "Central African Republic",
    "BI": "Burundi",
    "MW": "Malawi",
    "ZM": "Zambia",
    "ZW": "Zimbabwe",
    "BW": "Botswana",
    "NA": "Namibia",
    "LS": "Lesotho",
    "SZ": "Eswatini",
    "MG": "Madagascar",
    "MU": "Mauritius",
    "SC": "Seychelles",
    "KM": "Comoros",
    "SA": "Saudi Arabia",
    "AE": "United Arab Emirates",
    "QA": "Qatar",
    "KW": "Kuwait",
    "BH": "Bahrain",
    "OM": "Oman",
    "YE": "Yemen",
    "IQ": "Iraq",
    "JO": "Jordan",
    "LB": "Lebanon",
    "SY": "Syria",
    "PS": "Palestine",
    "IL": "Israel",
    "TR": "Turkey",
    "IR": "Iran",
    "FR": "France",
    "ES": "Spain",
    "IT": "Italy",
    "DE": "Germany",
    "GB": "United Kingdom",
    "US": "United States",
    "CA": "Canada",
}

COUNTRY_TO_REGION = {
    name.lower(): region for region, name in REGION_TO_COUNTRY.items()
}


@dataclass(frozen=True)
class ParsedPhone:
    e164: str
    country: str
    calling_code: str
    national_number: str
    region: str

    @property
    def digit_key(self) -> str:
        return _DIGIT_KEY.sub("", self.e164)


def cell_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def looks_like_phone(value: object) -> bool:
    digits = _DIGIT_KEY.sub("", cell_text(value))
    return 8 <= len(digits) <= 15


def digit_key(phone: str) -> str:
    return _DIGIT_KEY.sub("", phone or "")


def country_name_for_region(region: str) -> str:
    code = (region or "").strip().upper()
    if code in REGION_TO_COUNTRY:
        return REGION_TO_COUNTRY[code]
    return code.title() if code else ""


def region_for_country_name(name: str) -> str | None:
    text = (name or "").strip().lower()
    if not text:
        return None
    if text in COUNTRY_TO_REGION:
        return COUNTRY_TO_REGION[text]
    compact = re.sub(r"[^a-z]+", "", text)
    for country, region in COUNTRY_TO_REGION.items():
        if re.sub(r"[^a-z]+", "", country) == compact:
            return region
    if len(text) == 2 and text.upper() in REGION_TO_COUNTRY:
        return text.upper()
    return None


def region_hint_from_filename(path: Path | str) -> str | None:
    stem = Path(path).stem.lower().replace("_", " ").replace("-", " ")
    for country, region in COUNTRY_TO_REGION.items():
        if country in stem:
            return region
    return None


def parse_phone(value: object, region_hint: str | None = None) -> ParsedPhone | None:
    raw = cell_text(value)
    if not raw:
        return None
    digits = digit_key(raw)
    if len(digits) < 8 or len(digits) > 15:
        return None
    region = (region_hint or "").strip().upper() or None
    candidates: list[tuple[str, str | None]] = []
    if raw.startswith("+"):
        candidates.append((raw, None))
    if digits.startswith("00"):
        candidates.append(("+" + digits[2:], None))
    else:
        candidates.append(("+" + digits, None))
    if region:
        candidates.append((raw, region))
        candidates.append((digits, region))
        if digits.startswith("0"):
            candidates.append((digits, region))
        else:
            candidates.append(("0" + digits, region))
    seen: set[tuple[str, str | None]] = set()
    for number, default_region in candidates:
        key = (number, default_region)
        if key in seen:
            continue
        seen.add(key)
        parsed = _try_parse(number, default_region)
        if parsed is not None:
            return parsed
    return None


def calling_code_from_phone(phone: str, country: str = "") -> str:
    region = region_for_country_name(country)
    parsed = parse_phone(phone, region)
    if parsed is not None:
        return parsed.calling_code
    return ""


def _try_parse(number: str, region: str | None) -> ParsedPhone | None:
    try:
        parsed = phonenumbers.parse(number, region)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(parsed):
        return None
    iso = phonenumbers.region_code_for_number(parsed) or (region or "")
    e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    calling_code = str(parsed.country_code or "")
    national = str(parsed.national_number or "")
    country = country_name_for_region(iso)
    if not e164.startswith("+") or not calling_code or not national:
        return None
    return ParsedPhone(
        e164=e164,
        country=country,
        calling_code=calling_code,
        national_number=national,
        region=iso,
    )
