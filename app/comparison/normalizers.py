from decimal import Decimal, ROUND_HALF_UP
import re


COUNTRY_SYNONYMS = {
    "us": "United States",
    "usa": "United States",
    "unitedstates": "United States",
    "unitedstatesofamerica": "United States",
    "uk": "United Kingdom",
    "unitedkingdom": "United Kingdom",
    "greatbritain": "United Kingdom",
    "england": "United Kingdom",
    "france": "France",
    "italy": "Italy",
    "spain": "Spain",
    "portugal": "Portugal",
    "germany": "Germany",
    "ireland": "Ireland",
    "canada": "Canada",
    "mexico": "Mexico",
    "argentina": "Argentina",
    "chile": "Chile",
    "australia": "Australia",
    "newzealand": "New Zealand",
    "southafrica": "South Africa",
    "japan": "Japan",
    "china": "China",
}

ML_PER_FLUID_OUNCE = Decimal("29.5735295625")


def stripped_or_none(value: str | None) -> str | None:
    if value is None:
        return None

    stripped = value.strip()
    return stripped or None


def normalize_country(value: str | None) -> str | None:
    stripped = stripped_or_none(value)
    if stripped is None:
        return None

    key = re.sub(r"[^a-z0-9]", "", stripped.lower())
    return COUNTRY_SYNONYMS.get(key)


def parse_abv(value: str | None) -> Decimal | None:
    stripped = stripped_or_none(value)
    if stripped is None:
        return None

    percent_match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)\s*%", stripped)
    if percent_match:
        return _quantize_abv(Decimal(percent_match.group(1)))

    alc_vol_match = re.search(
        r"(?<!\d)(\d+(?:\.\d+)?)\s*(?:alc\.?\s*/?\s*vol\.?|abv|alcohol\s+by\s+volume)",
        stripped,
        flags=re.IGNORECASE,
    )
    if alc_vol_match:
        return _quantize_abv(Decimal(alc_vol_match.group(1)))

    proof_match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)\s*proof\b", stripped, flags=re.IGNORECASE)
    if proof_match:
        return _quantize_abv(Decimal(proof_match.group(1)) / Decimal("2"))

    number_match = re.search(r"(?<!\d)(\d+(?:\.\d+)?)(?!\d)", stripped)
    if number_match:
        return _quantize_abv(Decimal(number_match.group(1)))

    return None


def parse_net_contents_ml(value: str | None) -> Decimal | None:
    stripped = stripped_or_none(value)
    if stripped is None:
        return None

    match = re.search(
        r"(?<!\d)(\d+(?:\.\d+)?)\s*"
        r"(fluid\s*ounces?|fl\.?\s*oz\.?|floz|ml|milliliters?|millilitres?|cl|centiliters?|centilitres?|l|liters?|litres?|oz)\b",
        stripped,
        flags=re.IGNORECASE,
    )
    if not match:
        return None

    quantity = Decimal(match.group(1))
    unit = re.sub(r"[^a-z]", "", match.group(2).lower())

    if unit in {"ml", "milliliter", "milliliters", "millilitre", "millilitres"}:
        return _quantize_ml(quantity)
    if unit in {"l", "liter", "liters", "litre", "litres"}:
        return _quantize_ml(quantity * Decimal("1000"))
    if unit in {"cl", "centiliter", "centiliters", "centilitre", "centilitres"}:
        return _quantize_ml(quantity * Decimal("10"))
    if unit in {"floz", "fluidounce", "fluidounces", "oz"}:
        return _quantize_ml(quantity * ML_PER_FLUID_OUNCE)

    return None


def format_abv(value: Decimal | None) -> str | None:
    if value is None:
        return None

    return f"{value:.1f}"


def format_ml(value: Decimal | None) -> str | None:
    if value is None:
        return None

    formatted = f"{value:.3f}"
    return formatted.rstrip("0").rstrip(".")


def _quantize_abv(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def _quantize_ml(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
