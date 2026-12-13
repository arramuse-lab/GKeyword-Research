#!/usr/bin/env python3
"""Google Suggest keyword research CLI for German and European markets.

Collects autocomplete suggestions from the public Google Suggest endpoint using
only the Python 3 standard library (no API key or third-party packages). Supports
a-z alphabet expansion, German and English intent triggers, current/next-year
and seasonal triggers, 5-class intent classification with word boundaries, SEO
target page mapping, Google Keyword Planner CSV import for real search volume
and CPC, Google Trends comparison links, proxy and final SEO priority scoring
(0-100), terminal tables and summaries, and optional CSV export.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import http.client
import io
import json
import math
import re
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

# ============================================================================
# Network, Region, and Google Trends Configuration
# ============================================================================
SUGGEST_ENDPOINT = "https://suggestqueries.google.com/complete/search"
TRENDS_ENDPOINT = "https://trends.google.com/trends/explore"
REQUEST_TIMEOUT_SECONDS: float = 10.0
REQUEST_DELAY_SECONDS: float = 0.3
DEFAULT_MAX_TABLE_ROWS: int = 100
MAX_TRENDS_KEYWORDS: int = 5
DEFAULT_TIME_RANGE: str = "12m"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) "
    "Gecko/20100101 Firefox/128.0"
)

# Maps CLI time range codes to the Google Trends `date` parameter.
TRENDS_RANGE_MAP: dict[str, str] = {
    "7d": "now 7-d",
    "30d": "today 1-m",
    "90d": "today 3-m",
    "12m": "today 12-m",
    "5y": "today 5-y",
}
SUPPORTED_RANGES: tuple[str, ...] = tuple(TRENDS_RANGE_MAP.keys())

# Maps target country codes (gl) to default Google Suggest language codes (hl).
COUNTRY_DEFAULT_LANGUAGE: dict[str, str] = {
    "DE": "de",
    "AT": "de",
    "CH": "de",
    "NL": "nl",
    "FR": "fr",
    "PL": "pl",
    "IT": "it",
    "ES": "es",
    "GB": "en",
}
SUPPORTED_COUNTRIES: tuple[str, ...] = tuple(COUNTRY_DEFAULT_LANGUAGE.keys())

# ============================================================================
# Proxy Priority Score Weights (0 - 100 Range)
# IMPORTANT: This score is a relative priority proxy derived from Google
# Suggest signals. It is NOT monthly search volume.
# ============================================================================
FREQUENCY_SCORE_WEIGHT: float = 0.45
POSITION_SCORE_WEIGHT: float = 0.25
INTENT_SCORE_WEIGHT: float = 0.30

# Per-intent class weights (0.0 - 1.0 scale):
# transactional highest, followed by local, consideration, informational, general.
INTENT_WEIGHTS: dict[str, float] = {
    "transactional": 1.00,
    "local": 0.85,
    "consideration": 0.70,
    "informational": 0.45,
    "general": 0.25,
}
INTENT_ORDER: tuple[str, ...] = (
    "transactional",
    "local",
    "consideration",
    "informational",
    "general",
)

# Maps each intent class to a recommended SEO target page type (one intent, one page).
INTENT_TARGET_PAGE: dict[str, str] = {
    "transactional": "product/pricing page",
    "consideration": "comparison/review page",
    "informational": "guide article",
    "local": "location page",
    "general": "category/topic page",
}

# Reference parameters for proxy score normalization.
MAX_REF_SUGGESTION_POSITION: int = 10
MIN_REF_FREQUENCY: int = 5

# ============================================================================
# Final SEO Priority Score Constants (0 - 100 Range)
# Formula:
#   priority_score = (base_score * INTENT_WEIGHTS[intent] * long_tail_factor)
#                    / PRIORITY_NORMALIZATION_FACTOR
# where:
#   - base_score = log-normalized real volume (0-100) when available from
#     Google Keyword Planner import, or proxy_score otherwise.
#   - long_tail_factor: bonus for >= 3 words, neutral for 2 words, penalty for 1 word.
#   - PRIORITY_NORMALIZATION_FACTOR keeps the final range in 0.0 - 100.0
#     without clamping or saturating top keywords prematurely.
# ============================================================================
MIN_REF_VOLUME: float = 1000.0
LONG_TAIL_WORD_THRESHOLD: int = 3
LONG_TAIL_SHORT_FACTOR: float = 0.75   # 1 word (penalty: broad, competitive head term)
LONG_TAIL_MEDIUM_FACTOR: float = 1.00  # 2 words (neutral)
LONG_TAIL_LONG_FACTOR: float = 1.20    # >= 3 words (long-tail opportunity bonus)
PRIORITY_NORMALIZATION_FACTOR: float = (
    max(INTENT_WEIGHTS.values()) * LONG_TAIL_LONG_FACTOR
)

# Data source markers and Keyword Planner CSV parser settings.
DATA_SOURCE_PROXY: str = "proxy"
DATA_SOURCE_KP: str = "keyword-planner"
KP_CSV_CANDIDATE_DELIMITERS: tuple[str, ...] = ("\t", ";", ",")

# ============================================================================
# Intent and Seasonal Trigger Words for Query Expansion
# Note: Languages other than German ('de') and English ('en') use a-z alphabet
# expansion plus current/next-year triggers without language-specific intent triggers.
# ============================================================================
DE_PREFIX_TRIGGERS: tuple[str, ...] = (
    "wie",
    "was",
    "warum",
    "wo",
    "wann",
    "welche",
    "beste",
    "besten",
)
DE_SUFFIX_TRIGGERS: tuple[str, ...] = (
    "kaufen",
    "preis",
    "günstig",
    "test",
    "vergleich",
    "erfahrungen",
    "bewertung",
    "anleitung",
    "in der nähe",
)
DE_SEASON_TRIGGERS: tuple[str, ...] = (
    "im winter",
    "im sommer",
)

EN_PREFIX_TRIGGERS: tuple[str, ...] = (
    "how",
    "what",
    "why",
    "best",
    "buy",
    "cheap",
)
EN_SUFFIX_TRIGGERS: tuple[str, ...] = (
    "price",
    "review",
    "vs",
    "near me",
)

# ============================================================================
# 5-Class Intent Classification Regex Patterns (Word Boundaries \b)
# Priority when multiple classes match:
# 1. transactional -> 2. local -> 3. consideration -> 4. informational -> 5. general
# ============================================================================
_TRANSACTIONAL_PATTERN = re.compile(
    r"\b(?:"
    r"kaufen|"
    r"preis(?:e|en|liste|vergleich|wert)?|"
    r"bestellen|"
    r"(?:online-?|web-?)?shops?|"
    r"angebot(?:e|en)?|"
    r"(?:günstig|guenstig)(?:e|er|es|en|ste|sten)?|"
    r"rabatt(?:e|en|code|codes|aktion)?|"
    r"buy|"
    r"prices?|"
    r"cheap(?:er|est)?|"
    r"orders?|"
    r"deals?"
    r")\b",
    re.IGNORECASE,
)

_LOCAL_PATTERN = re.compile(
    r"\b(?:"
    r"in\s+(?:der|meiner)\s+(?:nähe|naehe)|"
    r"near\s+me"
    r")\b",
    re.IGNORECASE,
)

_CONSIDERATION_PATTERN = re.compile(
    r"\b(?:"
    r"best(?:e[rns]?)?|"
    r"test(?:s|bericht(?:e)?|sieger)?|"
    r"produkttest(?:s)?|"
    r"warentest|"
    r"vergleich(?:e|en|stest)?|"
    r"erfahrung(?:en|sbericht(?:e)?)?|"
    r"bewertung(?:en)?|"
    r"reviews?|"
    r"vs|"
    r"alternative[ns]?"
    r")\b",
    re.IGNORECASE,
)

_INFORMATIONAL_PATTERN = re.compile(
    r"\b(?:"
    r"wie|"
    r"was|"
    r"warum|"
    r"[a-zäöüß]*anleitung(?:en)?|"
    r"(?:erklärung|erklaerung)(?:en)?|"
    r"how|"
    r"what|"
    r"why|"
    r"guides?"
    r")\b",
    re.IGNORECASE,
)

CSV_COLUMNS: tuple[str, ...] = (
    "keyword",
    "intent",
    "proxy_score",
    "frequency",
    "avg_position",
    "seed_keyword",
    "real_volume",
    "cpc_low",
    "cpc_high",
    "data_source",
    "target_page",
    "priority_score",
    "trends_link",
)


@dataclass(frozen=True)
class ResearchQuery:
    """A single expanded query paired with its origin seed keyword."""

    query: str
    seed_keyword: str


@dataclass(frozen=True)
class SuggestionObservation:
    """A single Google Suggest occurrence with its origin seed and list position."""

    keyword: str
    seed_keyword: str
    position: int


@dataclass(frozen=True)
class RequestStats:
    """Execution statistics for Google Suggest requests."""

    planned_total: int
    processed_total: int
    succeeded: int
    failed: int
    raw_suggestions_total: int
    interrupted_by_user: bool = False


@dataclass(frozen=True)
class KeywordPlannerEntry:
    """Real volume and CPC data parsed from a Google Keyword Planner CSV export."""

    keyword: str
    real_volume: str = ""
    numeric_volume: float | None = None
    cpc_low: str = ""
    cpc_high: str = ""

    @property
    def has_data(self) -> bool:
        """True if at least one real metric (volume or CPC) is populated."""
        return bool(self.real_volume or self.cpc_low or self.cpc_high)


@dataclass(frozen=True)
class KeywordResult:
    """A deduplicated keyword with autocomplete metrics, KP data, and SEO scores."""

    keyword: str
    intent: str
    target_page: str
    priority_score: float
    proxy_score: float
    frequency: int
    avg_position: float
    seed_keywords: tuple[str, ...]
    real_volume: str = ""
    cpc_low: str = ""
    cpc_high: str = ""
    data_source: str = DATA_SOURCE_PROXY


def normalize_keyword(text: str) -> str:
    """Collapse repeated whitespace and convert text to lowercase."""
    return re.sub(r"\s+", " ", text.strip()).lower()


def primary_language_code(language: str) -> str:
    """Extract the 2-letter primary language code (for example 'de' from 'de-AT')."""
    return language.strip().lower().split("-")[0].split("_")[0]


def default_language_for_country(country: str) -> str:
    """Return the default Google Suggest language code for a supported country.

    Args:
        country: Supported 2-letter ISO country code (for example 'DE', 'GB').

    Returns:
        Default 2-letter language code (for example 'de', 'en', 'nl').

    Raises:
        ValueError: If the country code is not supported.
    """
    code = country.strip().upper()
    if code not in COUNTRY_DEFAULT_LANGUAGE:
        supported = ", ".join(SUPPORTED_COUNTRIES)
        raise ValueError(
            f"Country '{country}' is not supported. Choose one of: {supported}."
        )
    return COUNTRY_DEFAULT_LANGUAGE[code]


def resolve_language(country: str, language_override: str | None = None) -> str:
    """Resolve the active language code from --language or the country default."""
    if language_override is not None and language_override.strip():
        return language_override.strip().lower()
    return default_language_for_country(country)


def classify_intent(keyword: str) -> str:
    """Classify search intent into 5 classes using word boundaries.

    Priority when multiple classes match:
    1. transactional
    2. local
    3. consideration
    4. informational
    5. general
    """
    text = normalize_keyword(keyword)
    if _TRANSACTIONAL_PATTERN.search(text):
        return "transactional"
    if _LOCAL_PATTERN.search(text):
        return "local"
    if _CONSIDERATION_PATTERN.search(text):
        return "consideration"
    if _INFORMATIONAL_PATTERN.search(text):
        return "informational"
    return "general"


def calculate_proxy_score(
    frequency: int,
    max_frequency: int,
    avg_position: float,
    intent: str,
) -> float:
    """Calculate the proxy priority score (0.0 - 100.0) from Google Suggest signals.

    DATA HONESTY NOTE: This score is NOT monthly search volume. It is a weighted
    proxy indicator combining:
    - Appearance frequency (log-scaled, weight FREQUENCY_SCORE_WEIGHT)
    - Average suggestion position (weight POSITION_SCORE_WEIGHT)
    - Intent class weight (weight INTENT_SCORE_WEIGHT)
    """
    if frequency <= 0:
        frequency_score = 0.0
    else:
        max_scale = max(max_frequency, MIN_REF_FREQUENCY, frequency)
        frequency_score = math.log1p(frequency) / math.log1p(max_scale)
        frequency_score = max(0.0, min(1.0, frequency_score))

    safe_position = max(1.0, float(avg_position))
    position_score = (
        MAX_REF_SUGGESTION_POSITION - safe_position + 1.0
    ) / MAX_REF_SUGGESTION_POSITION
    position_score = max(0.0, min(1.0, position_score))

    intent_score = INTENT_WEIGHTS.get(intent, INTENT_WEIGHTS["general"])

    raw_score = 100.0 * (
        FREQUENCY_SCORE_WEIGHT * frequency_score
        + POSITION_SCORE_WEIGHT * position_score
        + INTENT_SCORE_WEIGHT * intent_score
    )
    return round(max(0.0, min(100.0, raw_score)), 1)


def trends_date_param(time_range: str) -> str:
    """Map a CLI range code (7d/30d/90d/12m/5y) to the Google Trends `date` value."""
    code = time_range.strip().lower()
    if code not in TRENDS_RANGE_MAP:
        supported = ", ".join(SUPPORTED_RANGES)
        raise ValueError(
            f"Time range '{time_range}' is not supported. Choose one of: {supported}."
        )
    return TRENDS_RANGE_MAP[code]


def build_trends_link(
    keywords: Sequence[str],
    country: str = "DE",
    time_range: str = DEFAULT_TIME_RANGE,
    max_keywords: int = MAX_TRENDS_KEYWORDS,
) -> str:
    """Build a Google Trends Explore comparison link for up to 5 top keywords.

    Sets `q` to up to `max_keywords` unique keywords separated by URL-encoded
    commas, `geo` to the target country code, and `date` from the `--range` map.
    Returns an empty string if no valid keywords are provided.
    """
    country_code = country.strip().upper()
    if country_code not in COUNTRY_DEFAULT_LANGUAGE:
        supported = ", ".join(SUPPORTED_COUNTRIES)
        raise ValueError(
            f"Country '{country}' is not supported. Choose one of: {supported}."
        )
    date_param = trends_date_param(time_range)

    limit = max(1, int(max_keywords))
    selected: list[str] = []
    seen: set[str] = set()
    for word in keywords:
        # Replace internal commas so a single keyword is not split inside `q`.
        cleaned = re.sub(r"\s+", " ", str(word).replace(",", " ").strip())
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            selected.append(cleaned)
            if len(selected) >= limit:
                break

    if not selected:
        return ""

    params = {
        "geo": country_code,
        "date": date_param,
        "q": ",".join(selected),
    }
    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    return f"{TRENDS_ENDPOINT}?{query}"


def build_year_triggers(reference_year: int | None = None) -> tuple[str, str]:
    """Return the current year and next year as strings for query expansion."""
    year = reference_year if reference_year is not None else datetime.date.today().year
    return (str(year), str(year + 1))


def resolve_target_page(intent: str) -> str:
    """Map an intent class to its recommended SEO target page type."""
    return INTENT_TARGET_PAGE.get(intent, INTENT_TARGET_PAGE["general"])


def count_words(keyword: str) -> int:
    """Count words in a normalized keyword."""
    text = normalize_keyword(keyword)
    return len(text.split()) if text else 0


def long_tail_factor(keyword: str) -> float:
    """Return the long-tail opportunity multiplier based on word count.

    - 3 or more words: bonus (LONG_TAIL_LONG_FACTOR)
    - 2 words: neutral (LONG_TAIL_MEDIUM_FACTOR)
    - 1 word: penalty (LONG_TAIL_SHORT_FACTOR)
    """
    word_count = count_words(keyword)
    if word_count >= LONG_TAIL_WORD_THRESHOLD:
        return LONG_TAIL_LONG_FACTOR
    if word_count <= 1:
        return LONG_TAIL_SHORT_FACTOR
    return LONG_TAIL_MEDIUM_FACTOR


def normalize_real_volume(numeric_volume: float, max_volume: float) -> float:
    """Log-normalize real search volume onto a 0.0 - 100.0 scale."""
    if numeric_volume <= 0:
        return 0.0
    max_scale = max(max_volume, MIN_REF_VOLUME, numeric_volume)
    score = 100.0 * (math.log1p(numeric_volume) / math.log1p(max_scale))
    return max(0.0, min(100.0, score))


def calculate_priority_score(
    base_score: float,
    intent: str,
    keyword: str,
) -> float:
    """Calculate the final SEO priority score (0.0 - 100.0).

    Formula:
        (base_score * INTENT_WEIGHTS[intent] * long_tail_factor)
        / PRIORITY_NORMALIZATION_FACTOR

    Where base_score is the log-normalized real volume (when available from
    --import-kp) or proxy_score otherwise.
    """
    safe_base = max(0.0, min(100.0, float(base_score)))
    intent_weight = INTENT_WEIGHTS.get(intent, INTENT_WEIGHTS["general"])
    lt_factor = long_tail_factor(keyword)
    raw_score = (
        safe_base * intent_weight * lt_factor
    ) / PRIORITY_NORMALIZATION_FACTOR
    return round(max(0.0, min(100.0, raw_score)), 1)


# ============================================================================
# Tolerant Google Keyword Planner CSV Parser (English, Indonesian, German)
# ============================================================================
_KP_KEYWORD_COLUMNS: frozenset[str] = frozenset(
    {
        "keyword",
        "keywords",
        "kata kunci",
        "suchbegriff",
        "suchbegriffe",
        "search term",
        "search terms",
        "istilah penelusuran",
    }
)
_KP_VOLUME_COLUMNS: frozenset[str] = frozenset(
    {
        "avg monthly searches",
        "average monthly searches",
        "monthly searches",
        "search volume",
        "rata rata penelusuran bulanan",
        "rata rata pencarian bulanan",
        "volume penelusuran",
        "volume pencarian",
        "durchschnittliche monatliche suchanfragen",
        "durchschn suchanfragen pro monat",
        "suchanfragen pro monat",
        "monatliche suchanfragen",
        "suchvolumen",
    }
)
_KP_CPC_LOW_COLUMNS: frozenset[str] = frozenset(
    {
        "top of page bid low range",
        "cpc low",
        "low cpc",
        "cpc rendah",
        "cpc niedrig",
        "tawaran bagian atas halaman rentang rendah",
        "bid bagian atas halaman rentang rendah",
        "tawaran di bagian atas halaman rentang rendah",
        "tawaran halaman atas rentang rendah",
        "gebot für obere positionen niedriger bereich",
        "gebot fuer obere positionen niedriger bereich",
        "gebot für obere positionen auf der seite niedriger bereich",
        "gebot fuer obere positionen auf der seite niedriger bereich",
        "gebot für obere positionen unterer bereich",
        "gebot fuer obere positionen unterer bereich",
        "gebot für seite oben niedriger bereich",
        "gebot fuer seite oben niedriger bereich",
    }
)
_KP_CPC_HIGH_COLUMNS: frozenset[str] = frozenset(
    {
        "top of page bid high range",
        "cpc high",
        "high cpc",
        "cpc tinggi",
        "cpc hoch",
        "tawaran bagian atas halaman rentang tinggi",
        "bid bagian atas halaman rentang tinggi",
        "tawaran di bagian atas halaman rentang tinggi",
        "tawaran halaman atas rentang tinggi",
        "gebot für obere positionen hoher bereich",
        "gebot fuer obere positionen hoher bereich",
        "gebot für obere positionen auf der seite hoher bereich",
        "gebot fuer obere positionen auf der seite hoher bereich",
        "gebot für obere positionen oberer bereich",
        "gebot fuer obere positionen oberer bereich",
        "gebot für seite oben hoher bereich",
        "gebot fuer seite oben hoher bereich",
    }
)
_KP_EMPTY_MARKERS: frozenset[str] = frozenset(
    {"", "-", "--", "---", "—", "–", "n/a", "na", "null", "none"}
)
_KP_TOP_BID_PATTERN = re.compile(
    r"(?:top of page bid|bagian atas halaman|halaman atas|"
    r"gebot (?:für|fuer) (?:obere position|seite oben))",
    re.IGNORECASE,
)
_KP_LOW_RANGE_PATTERN = re.compile(
    r"\b(?:low|rendah|niedrig\w*|unterer?)\b",
    re.IGNORECASE,
)
_KP_HIGH_RANGE_PATTERN = re.compile(
    r"\b(?:high|tinggi|hoch|hoh\w*|oberer)\b",
    re.IGNORECASE,
)


def _normalize_column_name(name: str) -> str:
    """Normalize a CSV header name for cross-language matching."""
    cleaned = name.replace("\ufeff", "").strip().lower()
    return re.sub(r"[^\w]+", " ", cleaned).strip()


def _identify_column_role(column_name: str) -> str | None:
    """Identify a Keyword Planner column role (keyword/volume/cpc_low/cpc_high)."""
    norm = _normalize_column_name(column_name)
    if not norm:
        return None
    if norm in _KP_KEYWORD_COLUMNS:
        return "keyword"
    if norm in _KP_VOLUME_COLUMNS:
        return "volume"
    if norm in _KP_CPC_LOW_COLUMNS:
        return "cpc_low"
    if norm in _KP_CPC_HIGH_COLUMNS:
        return "cpc_high"

    if (
        "monthly search" in norm
        or "penelusuran bulanan" in norm
        or "pencarian bulanan" in norm
        or ("suchanfragen" in norm and ("monat" in norm or "durchschn" in norm))
    ):
        return "volume"

    if _KP_TOP_BID_PATTERN.search(norm):
        if _KP_LOW_RANGE_PATTERN.search(norm):
            return "cpc_low"
        if _KP_HIGH_RANGE_PATTERN.search(norm):
            return "cpc_high"

    return None


def _is_empty_kp_value(text: str) -> bool:
    """True if a Keyword Planner CSV cell is empty or a dash placeholder."""
    cleaned = text.replace("\ufeff", "").replace("\xa0", " ").strip().lower()
    return cleaned in _KP_EMPTY_MARKERS


def _parse_flexible_decimal(
    number_text: str,
    three_digit_always_thousands: bool = True,
) -> float | None:
    """Parse a number string using English, German, or Indonesian separators."""
    s = re.sub(r"\s+", "", number_text.strip())
    if not s:
        return None

    has_dot = "." in s
    has_comma = "," in s

    if has_dot and has_comma:
        # The rightmost separator is the decimal separator.
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif has_comma:
        if s.count(",") > 1:
            s = s.replace(",", "")
        else:
            left, right = s.split(",")
            if three_digit_always_thousands and len(right) == 3 and left and left != "0":
                s = left + right
            else:
                s = f"{left}.{right}"
    elif has_dot:
        if s.count(".") > 1:
            s = s.replace(".", "")
        else:
            left, right = s.split(".")
            if three_digit_always_thousands and len(right) == 3 and left and left != "0":
                s = left + right
            else:
                s = f"{left}.{right}"

    try:
        return float(s)
    except ValueError:
        return None


def _parse_volume_unit(token: str) -> float | None:
    """Parse a single search volume value, including K/M/Tsd./rb/jt unit suffixes."""
    cleaned = token.replace("\xa0", " ").strip()
    match = re.fullmatch(
        r"([0-9][0-9.,\s]*)\s*(k|tsd\.?|rb|ribu|m|mio\.?|jt|juta)?",
        cleaned,
        re.IGNORECASE,
    )
    if not match:
        return None

    number_part = match.group(1).strip()
    suffix = (match.group(2) or "").lower().rstrip(".")

    if suffix in ("k", "tsd", "rb", "ribu"):
        multiplier = 1_000.0
    elif suffix in ("m", "mio", "jt", "juta"):
        multiplier = 1_000_000.0
    else:
        multiplier = 1.0

    # When a suffix is present (e.g. 1,5K or 1.5K), a dot or comma is almost always decimal.
    value = _parse_flexible_decimal(
        number_part,
        three_digit_always_thousands=(multiplier == 1.0),
    )
    if value is None or value < 0:
        return None
    return value * multiplier


def parse_kp_volume(raw_value: str) -> tuple[str, float | None]:
    """Parse a Keyword Planner volume cell into (display_text, numeric_value).

    - Single numbers (e.g. '12,100', '12.100', '1.5K') -> ('12100', 12100.0).
    - Non-advertiser ranges (e.g. '1K – 10K', '1.000 - 10.000') -> preserves a
      clean range string in `real_volume` without inventing an exact figure, and
      computes the geometric midpoint solely for `priority_score` normalization.
    - Empty / '-' / invalid -> ('', None).
    """
    if _is_empty_kp_value(raw_value):
        return "", None

    cleaned = re.sub(r"\s+", " ", raw_value.replace("\xa0", " ").strip())

    range_parts = re.split(
        r"\s*(?:[–—-]|(?:\b(?:to|bis|sampai)\b))\s*",
        cleaned,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    if len(range_parts) == 2 and range_parts[0] and range_parts[1]:
        low = _parse_volume_unit(range_parts[0])
        high = _parse_volume_unit(range_parts[1])
        if low is not None and high is not None:
            range_text = f"{range_parts[0].strip()} - {range_parts[1].strip()}"
            if low > 0 and high > 0:
                numeric = math.sqrt(low * high)
            else:
                numeric = (low + high) / 2.0
            return range_text, numeric

    single_value = _parse_volume_unit(cleaned)
    if single_value is None:
        return "", None

    rounded = round(single_value)
    return str(rounded), float(rounded)


def parse_kp_cpc(raw_value: str) -> str:
    """Parse a CPC (Top of page bid) cell into a 2-decimal string or empty string.

    Supports currency symbols (€, $, £, Rp, EUR, USD, CHF, IDR) as well as comma
    (DE/ID) and dot (EN) decimal formats. Never invents CPC values.
    """
    if _is_empty_kp_value(raw_value):
        return ""

    cleaned = raw_value.replace("\xa0", " ").strip()
    match = re.search(r"-?\d[\d.,\s]*\d|-?\d", cleaned)
    if not match:
        return ""

    token = match.group(0).strip()
    if token.startswith("-"):
        return ""

    value = _parse_flexible_decimal(token, three_digit_always_thousands=True)
    if value is None or value < 0:
        return ""
    return f"{value:.2f}"


def detect_kp_csv_header(
    lines: Sequence[str],
    max_scan_lines: int = 50,
) -> tuple[int, str, dict[str, int]]:
    """Detect the header row, delimiter (, ; tab), and column indices of a KP CSV.

    Automatically skips title and date-range metadata rows above the header.

    Raises:
        ValueError: If no recognizable header containing a keyword column is found.
    """
    best: tuple[tuple[int, int, int], int, str, dict[str, int]] | None = None
    non_empty_scanned = 0

    for index, line in enumerate(lines):
        if not line.strip():
            continue
        non_empty_scanned += 1
        if non_empty_scanned > max_scan_lines:
            break

        for delim_order, delimiter in enumerate(KP_CSV_CANDIDATE_DELIMITERS):
            try:
                cells = next(csv.reader([line], delimiter=delimiter))
            except csv.Error:
                continue
            if len(cells) < 2:
                continue

            col_map: dict[str, int] = {}
            for col_idx, col_name in enumerate(cells):
                role = _identify_column_role(col_name)
                if role is not None and role not in col_map:
                    col_map[role] = col_idx

            if "keyword" not in col_map:
                continue

            # Prefer the row with the most matched roles (keyword + volume + cpc low/high),
            # then the earliest row, then candidate delimiter order.
            rank_key = (len(col_map), -index, -delim_order)
            if best is None or rank_key > best[0]:
                best = (rank_key, index, delimiter, col_map)

    if best is None:
        raise ValueError(
            "Unrecognized Google Keyword Planner CSV header. Make sure the file "
            "has a keyword column (Keyword / Kata kunci / Suchbegriff) delimited "
            "by comma (,), semicolon (;), or tab."
        )

    _, header_index, selected_delimiter, column_map = best
    return header_index, selected_delimiter, column_map


def parse_keyword_planner_csv(text: str) -> dict[str, KeywordPlannerEntry]:
    """Parse Google Keyword Planner CSV export text into a normalized map."""
    lines = text.splitlines()
    if not lines:
        raise ValueError("Google Keyword Planner CSV file is empty.")

    header_index, delimiter, column_map = detect_kp_csv_header(lines)
    remaining_text = "\n".join(lines[header_index + 1 :])

    results: dict[str, KeywordPlannerEntry] = {}
    if not remaining_text.strip():
        return results

    idx_kw = column_map["keyword"]
    idx_vol = column_map.get("volume")
    idx_cpc_low = column_map.get("cpc_low")
    idx_cpc_high = column_map.get("cpc_high")

    reader = csv.reader(io.StringIO(remaining_text), delimiter=delimiter)
    for row in reader:
        if not row or idx_kw >= len(row):
            continue
        key = normalize_keyword(row[idx_kw])
        if not key:
            continue

        vol_text, vol_num = (
            parse_kp_volume(row[idx_vol])
            if idx_vol is not None and idx_vol < len(row)
            else ("", None)
        )
        cpc_low = (
            parse_kp_cpc(row[idx_cpc_low])
            if idx_cpc_low is not None and idx_cpc_low < len(row)
            else ""
        )
        cpc_high = (
            parse_kp_cpc(row[idx_cpc_high])
            if idx_cpc_high is not None and idx_cpc_high < len(row)
            else ""
        )

        existing = results.get(key)
        if existing is not None:
            # Preserve populated values when duplicate rows exist for the same keyword.
            if not vol_text and existing.real_volume:
                vol_text = existing.real_volume
                vol_num = existing.numeric_volume
            if not cpc_low and existing.cpc_low:
                cpc_low = existing.cpc_low
            if not cpc_high and existing.cpc_high:
                cpc_high = existing.cpc_high

        results[key] = KeywordPlannerEntry(
            keyword=key,
            real_volume=vol_text,
            numeric_volume=vol_num,
            cpc_low=cpc_low,
            cpc_high=cpc_high,
        )

    return results


def _decode_kp_csv_bytes(raw_bytes: bytes) -> str:
    """Decode Keyword Planner CSV bytes (UTF-16, UTF-8 BOM, UTF-8, or CP1252)."""
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes.decode("utf-8-sig")
    if b"\x00" in raw_bytes[:200]:
        try:
            return raw_bytes.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("latin-1", errors="replace")


def load_keyword_planner_file(file_path: str | Path) -> dict[str, KeywordPlannerEntry]:
    """Read and parse a Google Keyword Planner CSV export from disk."""
    path = Path(file_path)
    raw_bytes = path.read_bytes()
    text = _decode_kp_csv_bytes(raw_bytes)
    return parse_keyword_planner_csv(text)


def merge_keyword_planner_data(
    results: Sequence[KeywordResult],
    kp_data: Mapping[str, KeywordPlannerEntry] | None = None,
) -> list[KeywordResult]:
    """Merge Google Keyword Planner metrics and compute final priority scores.

    Matches rows by normalized keyword. Uses log-normalized real volume as the
    base score when available; otherwise falls back to proxy_score. Never
    invents CPC figures.
    """
    if not results:
        return []

    normalized_kp: dict[str, KeywordPlannerEntry] = {}
    if kp_data:
        for raw_key, entry in kp_data.items():
            norm_key = normalize_keyword(raw_key)
            if norm_key:
                normalized_kp[norm_key] = entry

    # Find the maximum real volume among matched keywords in this run.
    valid_volumes: list[float] = []
    for item in results:
        key = normalize_keyword(item.keyword)
        kp_entry = normalized_kp.get(key)
        if (
            kp_entry is not None
            and kp_entry.has_data
            and kp_entry.numeric_volume is not None
        ):
            valid_volumes.append(kp_entry.numeric_volume)
    max_real_volume = max(valid_volumes, default=0.0)

    merged: list[KeywordResult] = []
    for item in results:
        key = normalize_keyword(item.keyword)
        kp_entry = normalized_kp.get(key)
        if kp_entry is not None and kp_entry.has_data:
            real_volume = kp_entry.real_volume
            cpc_low = kp_entry.cpc_low
            cpc_high = kp_entry.cpc_high
            data_source = DATA_SOURCE_KP
            numeric_volume = kp_entry.numeric_volume
        else:
            real_volume = ""
            cpc_low = ""
            cpc_high = ""
            data_source = DATA_SOURCE_PROXY
            numeric_volume = None

        if numeric_volume is not None:
            base_score = normalize_real_volume(numeric_volume, max_real_volume)
        else:
            base_score = item.proxy_score

        target_page = resolve_target_page(item.intent)
        priority_score = calculate_priority_score(
            base_score=base_score,
            intent=item.intent,
            keyword=item.keyword,
        )
        merged.append(
            KeywordResult(
                keyword=item.keyword,
                intent=item.intent,
                target_page=target_page,
                priority_score=priority_score,
                proxy_score=item.proxy_score,
                frequency=item.frequency,
                avg_position=item.avg_position,
                seed_keywords=item.seed_keywords,
                real_volume=real_volume,
                cpc_low=cpc_low,
                cpc_high=cpc_high,
                data_source=data_source,
            )
        )

    merged.sort(
        key=lambda item: (
            -item.priority_score,
            -item.proxy_score,
            -item.frequency,
            item.avg_position,
            item.keyword,
        )
    )
    return merged


def aggregate_keywords(
    observations: Iterable[SuggestionObservation],
    kp_data: Mapping[str, KeywordPlannerEntry] | None = None,
) -> list[KeywordResult]:
    """Deduplicate suggestions, compute metrics, merge KP data, and sort results.

    Args:
        observations: Raw suggestion observations (keyword, origin seed, position).
        kp_data: Optional map of parsed Google Keyword Planner CSV metrics.

    Returns:
        Unique KeywordResult items sorted by priority_score descending,
        proxy_score descending, frequency descending, avg_position ascending,
        and keyword alphabetically.
    """
    accumulator: dict[str, dict[str, object]] = {}

    for obs in observations:
        if not isinstance(obs.keyword, str):
            continue
        cleaned = normalize_keyword(obs.keyword)
        if not cleaned:
            continue

        valid_position = max(1, int(obs.position))
        clean_seed = re.sub(r"\s+", " ", str(obs.seed_keyword).strip())

        entry = accumulator.get(cleaned)
        if entry is None:
            entry = {
                "frequency": 0,
                "position_sum": 0,
                "seed_list": [],
                "seen_seeds": set(),
            }
            accumulator[cleaned] = entry

        entry["frequency"] = int(entry["frequency"]) + 1
        entry["position_sum"] = int(entry["position_sum"]) + valid_position

        if clean_seed:
            seed_key = clean_seed.lower()
            seen_seeds: set[str] = entry["seen_seeds"]  # type: ignore[assignment]
            if seed_key not in seen_seeds:
                seen_seeds.add(seed_key)
                seed_list: list[str] = entry["seed_list"]  # type: ignore[assignment]
                seed_list.append(clean_seed)

    if not accumulator:
        return []

    max_frequency = max(int(item["frequency"]) for item in accumulator.values())

    initial_results: list[KeywordResult] = []
    for keyword, entry in accumulator.items():
        frequency = int(entry["frequency"])
        position_sum = int(entry["position_sum"])
        avg_position = round(position_sum / frequency, 2)
        intent = classify_intent(keyword)
        target_page = resolve_target_page(intent)
        proxy_score = calculate_proxy_score(
            frequency=frequency,
            max_frequency=max_frequency,
            avg_position=avg_position,
            intent=intent,
        )
        origin_seeds: list[str] = entry["seed_list"]  # type: ignore[assignment]
        initial_results.append(
            KeywordResult(
                keyword=keyword,
                intent=intent,
                target_page=target_page,
                priority_score=0.0,
                proxy_score=proxy_score,
                frequency=frequency,
                avg_position=avg_position,
                seed_keywords=tuple(origin_seeds),
            )
        )

    return merge_keyword_planner_data(initial_results, kp_data=kp_data)


def parse_seed_keywords(seed_args: Sequence[str]) -> list[str]:
    """Split comma-separated seed keyword arguments into a clean unique list."""
    combined = " ".join(seed_args)
    results: list[str] = []
    seen: set[str] = set()
    for part in combined.split(","):
        seed = re.sub(r"\s+", " ", part.strip())
        key = seed.lower()
        if seed and key not in seen:
            seen.add(key)
            results.append(seed)
    return results


def build_query_list(
    seed_keywords: Sequence[str],
    language: str = "de",
    no_alphabet: bool = False,
    reference_year: int | None = None,
) -> list[ResearchQuery]:
    """Build the expanded query list from seed keywords with origin tracking.

    - Always includes the original seed keyword.
    - Adds a-z alphabet expansion unless no_alphabet=True.
    - Adds German ('de') or English ('en') intent triggers.
    - Adds current and next year triggers for all languages, plus German
      seasonal phrases ('im winter', 'im sommer') when language is 'de'.
    """
    query_list: list[ResearchQuery] = []
    seen: set[str] = set()

    def add_query(text: str, origin_seed: str) -> None:
        cleaned = re.sub(r"\s+", " ", text.strip())
        key = cleaned.lower()
        if cleaned and key not in seen:
            seen.add(key)
            query_list.append(ResearchQuery(query=cleaned, seed_keyword=origin_seed))

    primary_lang = primary_language_code(language)
    if primary_lang == "de":
        prefix_triggers = DE_PREFIX_TRIGGERS
        suffix_triggers = DE_SUFFIX_TRIGGERS
        season_triggers = DE_SEASON_TRIGGERS
    elif primary_lang == "en":
        prefix_triggers = EN_PREFIX_TRIGGERS
        suffix_triggers = EN_SUFFIX_TRIGGERS
        season_triggers = ()
    else:
        prefix_triggers = ()
        suffix_triggers = ()
        season_triggers = ()

    year_triggers = build_year_triggers(reference_year)

    for seed in seed_keywords:
        clean_seed = re.sub(r"\s+", " ", seed.strip())
        if not clean_seed:
            continue
        seed_tokens = set(clean_seed.lower().split())
        add_query(clean_seed, clean_seed)
        if not no_alphabet:
            for letter in string.ascii_lowercase:
                add_query(f"{clean_seed} {letter}", clean_seed)
        for prefix in prefix_triggers:
            add_query(f"{prefix} {clean_seed}", clean_seed)
        for suffix in suffix_triggers:
            add_query(f"{clean_seed} {suffix}", clean_seed)
        for year_str in year_triggers:
            if year_str not in seed_tokens:
                add_query(f"{clean_seed} {year_str}", clean_seed)
        for season_phrase in season_triggers:
            add_query(f"{clean_seed} {season_phrase}", clean_seed)

    return query_list


def parse_suggest_response(text: str) -> list[str]:
    """Parse a Google Suggest JSON response (client=firefox)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise ValueError(f"Invalid JSON response: {err}") from err

    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ValueError("Google Suggest response does not match the firefox JSON format.")

    return [item for item in data[1] if isinstance(item, str) and item.strip()]


def fetch_google_suggestions(
    query: str,
    country: str,
    language: str,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> tuple[list[str], str | None]:
    """Fetch autocomplete suggestions from Google Suggest for a single query.

    Catches HTTP, network, timeout, and response parsing errors without crashing.
    """
    params = {
        "client": "firefox",
        "q": query,
        "hl": language.lower(),
        "gl": country.lower(),
        "ie": "utf-8",
        "oe": "utf-8",
    }
    url = f"{SUGGEST_ENDPOINT}?{urllib.parse.urlencode(params)}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": f"{language.lower()}-{country.upper()},{language.lower()};q=0.9",
    }
    request = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_content = response.read()
            charset = response.headers.get_content_charset() or "utf-8"
        try:
            text = raw_content.decode(charset)
        except (LookupError, UnicodeDecodeError):
            text = raw_content.decode("latin-1", errors="replace")
        return parse_suggest_response(text), None
    except urllib.error.HTTPError as err:
        return [], f"HTTP {err.code}: {err.reason}"
    except urllib.error.URLError as err:
        return [], f"Network error: {err.reason}"
    except (http.client.HTTPException, TimeoutError, OSError, ValueError) as err:
        return [], str(err)


def collect_suggestions(
    query_list: Sequence[ResearchQuery],
    country: str,
    language: str,
    delay_seconds: float = REQUEST_DELAY_SECONDS,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> tuple[list[SuggestionObservation], RequestStats]:
    """Fetch suggestions for all queries with polite delays and Ctrl+C handling."""
    all_observations: list[SuggestionObservation] = []
    succeeded = 0
    failed = 0
    interrupted_by_user = False
    total = len(query_list)
    tty_stderr = sys.stderr.isatty()
    has_progress_line = False

    def clear_progress() -> None:
        nonlocal has_progress_line
        if tty_stderr and has_progress_line:
            print("\r" + " " * 78 + "\r", end="", file=sys.stderr, flush=True)
            has_progress_line = False

    try:
        for index, query_item in enumerate(query_list, start=1):
            if tty_stderr:
                print(
                    f"\r[Progress] {index}/{total} queries "
                    f"(ok: {succeeded}, failed: {failed})...",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
                has_progress_line = True

            suggestions, err = fetch_google_suggestions(
                query_item.query,
                country=country,
                language=language,
                timeout=timeout,
            )
            if err is not None:
                failed += 1
                clear_progress()
                print(
                    f"[Warning] ({index}/{total}) Failed for '{query_item.query}': {err}",
                    file=sys.stderr,
                )
            else:
                succeeded += 1
                for position, suggestion_text in enumerate(suggestions, start=1):
                    all_observations.append(
                        SuggestionObservation(
                            keyword=suggestion_text,
                            seed_keyword=query_item.seed_keyword,
                            position=position,
                        )
                    )

            if index < total and delay_seconds > 0:
                time.sleep(delay_seconds)
    except KeyboardInterrupt:
        interrupted_by_user = True
        clear_progress()
        print(
            "\n[Info] Interrupted by user (Ctrl+C). "
            "Showing partial results collected so far...",
            file=sys.stderr,
        )
    finally:
        clear_progress()

    stats = RequestStats(
        planned_total=total,
        processed_total=succeeded + failed,
        succeeded=succeeded,
        failed=failed,
        raw_suggestions_total=len(all_observations),
        interrupted_by_user=interrupted_by_user,
    )
    return all_observations, stats


def _format_compact_cpc(item: KeywordResult) -> str:
    """Format a compact CPC range for terminal output without inventing numbers."""
    if item.cpc_low and item.cpc_high:
        return f"{item.cpc_low}-{item.cpc_high}"
    if item.cpc_low:
        return item.cpc_low
    if item.cpc_high:
        return item.cpc_high
    return "-"


def format_table(
    results: Sequence[KeywordResult],
    max_rows: int = DEFAULT_MAX_TABLE_ROWS,
) -> str:
    """Format keyword results as an ASCII terminal table sorted by priority score.

    Without Keyword Planner data:
        Priority Score | Proxy Score | Intent | Keyword | Frequency
    With Keyword Planner data:
        Priority Score | Proxy Score | Real Vol | CPC | Intent | Keyword | Frequency
    """
    if not results:
        return "No keyword suggestions found."

    limit = max(1, max_rows)
    shown = results[:limit]
    has_kp_data = any(item.data_source == DATA_SOURCE_KP for item in results)

    prio_texts = [f"{item.priority_score:.1f}" for item in shown]
    proxy_texts = [f"{item.proxy_score:.1f}" for item in shown]
    freq_texts = [str(item.frequency) for item in shown]

    if has_kp_data:
        vol_texts = [item.real_volume or "-" for item in shown]
        cpc_texts = [_format_compact_cpc(item) for item in shown]
        headers = (
            "Priority Score",
            "Proxy Score",
            "Real Vol",
            "CPC",
            "Intent",
            "Keyword",
            "Frequency",
        )
        w_prio = max(len(headers[0]), *(len(s) for s in prio_texts))
        w_proxy = max(len(headers[1]), *(len(s) for s in proxy_texts))
        w_vol = max(len(headers[2]), *(len(s) for s in vol_texts))
        w_cpc = max(len(headers[3]), *(len(s) for s in cpc_texts))
        w_intent = max(len(headers[4]), *(len(item.intent) for item in shown))
        w_kw = max(len(headers[5]), *(len(item.keyword) for item in shown))
        w_freq = max(len(headers[6]), *(len(f) for f in freq_texts))

        border = (
            f"+-{'-' * w_prio}-+-{'-' * w_proxy}-+-{'-' * w_vol}-+"
            f"-{'-' * w_cpc}-+-{'-' * w_intent}-+-{'-' * w_kw}-+"
            f"-{'-' * w_freq}-+"
        )
        lines = [
            border,
            (
                f"| {headers[0]:>{w_prio}} "
                f"| {headers[1]:>{w_proxy}} "
                f"| {headers[2]:>{w_vol}} "
                f"| {headers[3]:>{w_cpc}} "
                f"| {headers[4]:<{w_intent}} "
                f"| {headers[5]:<{w_kw}} "
                f"| {headers[6]:>{w_freq}} |"
            ),
            border,
        ]
        for item, p_t, s_t, v_t, c_t, f_t in zip(
            shown, prio_texts, proxy_texts, vol_texts, cpc_texts, freq_texts
        ):
            lines.append(
                f"| {p_t:>{w_prio}} "
                f"| {s_t:>{w_proxy}} "
                f"| {v_t:>{w_vol}} "
                f"| {c_t:>{w_cpc}} "
                f"| {item.intent:<{w_intent}} "
                f"| {item.keyword:<{w_kw}} "
                f"| {f_t:>{w_freq}} |"
            )
        lines.append(border)
    else:
        headers = (
            "Priority Score",
            "Proxy Score",
            "Intent",
            "Keyword",
            "Frequency",
        )
        w_prio = max(len(headers[0]), *(len(s) for s in prio_texts))
        w_proxy = max(len(headers[1]), *(len(s) for s in proxy_texts))
        w_intent = max(len(headers[2]), *(len(item.intent) for item in shown))
        w_kw = max(len(headers[3]), *(len(item.keyword) for item in shown))
        w_freq = max(len(headers[4]), *(len(f) for f in freq_texts))

        border = (
            f"+-{'-' * w_prio}-+-{'-' * w_proxy}-+-{'-' * w_intent}-+"
            f"-{'-' * w_kw}-+-{'-' * w_freq}-+"
        )
        lines = [
            border,
            (
                f"| {headers[0]:>{w_prio}} "
                f"| {headers[1]:>{w_proxy}} "
                f"| {headers[2]:<{w_intent}} "
                f"| {headers[3]:<{w_kw}} "
                f"| {headers[4]:>{w_freq}} |"
            ),
            border,
        ]
        for item, p_t, s_t, f_t in zip(shown, prio_texts, proxy_texts, freq_texts):
            lines.append(
                f"| {p_t:>{w_prio}} "
                f"| {s_t:>{w_proxy}} "
                f"| {item.intent:<{w_intent}} "
                f"| {item.keyword:<{w_kw}} "
                f"| {f_t:>{w_freq}} |"
            )
        lines.append(border)

    if len(results) > len(shown):
        lines.append(
            f"Showing top {len(shown)} of {len(results)} unique keywords "
            f"(limited by --max {limit}; --out CSV saves all unique results)."
        )

    lines.append(
        "Note: 'Priority Score' (0-100) combines the base score (log-normalized "
        "real volume when available, or Proxy Score), intent weight, and long-tail "
        "opportunity factor. 'Proxy Score' (0-100) comes from Google Suggest signals "
        "and is NOT monthly search volume."
    )
    return "\n".join(lines)


def format_summary(
    results: Sequence[KeywordResult],
    stats: RequestStats | None = None,
    country: str | None = None,
    language: str | None = None,
    time_range: str = DEFAULT_TIME_RANGE,
    trends_link: str | None = None,
    kp_import_file: str | None = None,
    kp_total_rows: int | None = None,
) -> str:
    """Build a summary with totals, KP match count, Trends link, intents, and SEO guidance."""
    total_unique = len(results)
    intent_counts: Counter[str] = Counter(item.intent for item in results)
    kp_matched_count = sum(1 for item in results if item.data_source == DATA_SOURCE_KP)
    kp_matched_pct = (kp_matched_count / total_unique * 100.0) if total_unique > 0 else 0.0

    date_param = trends_date_param(time_range)
    active_link = trends_link
    if active_link is None and results and country:
        active_link = build_trends_link(
            [item.keyword for item in results[:MAX_TRENDS_KEYWORDS]],
            country=country,
            time_range=time_range,
        )

    lines: list[str] = [
        "=== KEYWORD RESEARCH & SEO PRIORITY SUMMARY ===",
    ]
    if country and language:
        lines.append(f"Target country / language : {country} / {language}")
    lines.append(f"Trends time range         : {time_range} (date='{date_param}')")
    lines.append(f"Total unique keywords     : {total_unique}")
    if kp_import_file:
        file_info = f"file: {kp_import_file}"
        if kp_total_rows is not None:
            file_info += f", {kp_total_rows} unique entries loaded"
        lines.append(
            f"Matched with KP data      : {kp_matched_count} of {total_unique} keywords "
            f"({kp_matched_pct:.1f}%) [{file_info}]"
        )
    elif kp_matched_count > 0:
        lines.append(
            f"Matched with KP data      : {kp_matched_count} of {total_unique} keywords "
            f"({kp_matched_pct:.1f}%)"
        )
    else:
        lines.append(
            f"Matched with KP data      : 0 of {total_unique} keywords "
            "(without --import-kp; all use proxy score, no estimated CPC)"
        )

    lines.append("")
    lines.append(
        f"Google Trends link (up to {MAX_TRENDS_KEYWORDS} highest-priority keywords):"
    )
    if active_link:
        lines.append(f"  {active_link}")
        lines.append(
            "  Note: Autocomplete has no historical time series; check rising or "
            "falling interest and seasonality manually in the Google Trends chart above."
        )
    else:
        lines.append("  (No link available because no keywords were collected.)")

    lines.append("")
    lines.append("Keywords by intent:")
    for intent_class in INTENT_ORDER:
        count = intent_counts.get(intent_class, 0)
        pct = (count / total_unique * 100.0) if total_unique > 0 else 0.0
        target = resolve_target_page(intent_class)
        lines.append(
            f"  - {intent_class:<14}: {count:>4} ({pct:5.1f}%) -> {target}"
        )

    def append_top_list(title: str, target_intent: str, limit: int = 10) -> None:
        lines.append("")
        lines.append(f"{title}:")
        picked = [item for item in results if item.intent == target_intent][:limit]
        if not picked:
            lines.append(f"  (No keywords found in '{target_intent}')")
            return
        for rank, item in enumerate(picked, start=1):
            details = [
                f"priority: {item.priority_score:.1f}",
                f"proxy: {item.proxy_score:.1f}",
                f"freq: {item.frequency}",
                f"avg pos: {item.avg_position:.2f}",
            ]
            if item.data_source == DATA_SOURCE_KP:
                if item.real_volume:
                    details.append(f"real vol: {item.real_volume}")
                compact_cpc = _format_compact_cpc(item)
                if compact_cpc != "-":
                    details.append(f"cpc: {compact_cpc}")
            lines.append(f"  {rank:>2}. {item.keyword} [{' | '.join(details)}]")

    append_top_list(
        "Top 10 Transactional (by Priority Score)",
        "transactional",
    )
    append_top_list(
        "Top 10 Consideration (by Priority Score)",
        "consideration",
    )

    lines.append("")
    lines.append("SEO Recommendations & Target Page Map:")
    for intent_class in INTENT_ORDER:
        count = intent_counts.get(intent_class, 0)
        target = resolve_target_page(intent_class)
        examples = [item.keyword for item in results if item.intent == intent_class][:2]
        example_text = f" | examples: {', '.join(examples)}" if examples else ""
        lines.append(
            f"  - {intent_class:<14} -> {target:<23} ({count} keywords{example_text})"
        )
    lines.extend(
        [
            "  * Anti-cannibalization (One Intent, One Page): Map each intent group to",
            "    a single dedicated page. Avoid publishing two separate pages targeting",
            "    the same topic and intent, and keep sales pages (transactional) separate",
            "    from tutorial articles (informational) so they do not compete against",
            "    each other in Google search results.",
            "  * First-hand experience proof: Support pages with concrete usage evidence",
            "    such as original test photos or videos, real measurements, candid pros",
            "    and cons, and local pricing, warranty, and shipping details for the",
            "    target market to stand out from generic content.",
        ]
    )

    if stats is not None:
        run_status = (
            "Partial (stopped by user with Ctrl+C)"
            if stats.interrupted_by_user
            else "Completed"
        )
        lines.extend(
            [
                "",
                "Google Suggest request statistics:",
                f"  - Run status           : {run_status}",
                f"  - Planned queries      : {stats.planned_total}",
                f"  - Processed queries    : {stats.processed_total}",
                f"  - Requests succeeded   : {stats.succeeded}",
                f"  - Requests failed      : {stats.failed}",
                f"  - Raw suggestions      : {stats.raw_suggestions_total}",
            ]
        )

    lines.extend(
        [
            "",
            "Data honesty notice: Proxy Score (0-100) is derived from autocomplete signals "
            "and is NOT monthly search volume. This tool never invents volume or CPC figures. "
            "Check trend direction manually via the Google Trends link, then import a Google "
            "Keyword Planner export with --import-kp for real search volume and CPC.",
        ]
    )
    return "\n".join(lines)


def write_csv(
    results: Sequence[KeywordResult],
    stream: TextIO,
    trends_link: str = "",
) -> None:
    """Write all unique keyword results to a CSV text stream.

    The `trends_link` column is populated only on the top-ranked row (row 1) with
    the comparison link for up to 5 highest-priority keywords, and left blank on
    remaining rows to avoid repeating a long URL across every row.
    """
    writer = csv.writer(stream)
    writer.writerow(CSV_COLUMNS)
    for index, item in enumerate(results):
        writer.writerow(
            [
                item.keyword,
                item.intent,
                f"{item.proxy_score:.1f}",
                item.frequency,
                f"{item.avg_position:.2f}",
                "; ".join(item.seed_keywords),
                item.real_volume,
                item.cpc_low,
                item.cpc_high,
                item.data_source,
                item.target_page,
                f"{item.priority_score:.1f}",
                trends_link if index == 0 else "",
            ]
        )


def save_csv(
    results: Sequence[KeywordResult],
    file_path: str | Path,
    trends_link: str = "",
) -> Path:
    """Save unique keyword results to a UTF-8 CSV file."""
    path = Path(file_path)
    if path.parent and str(path.parent) != ".":
        path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8", newline="") as handle:
        write_csv(results, handle, trends_link=trends_link)
    return path


def validate_country(value: str) -> str:
    """Validate the --country CLI argument."""
    code = value.strip().upper()
    if code not in SUPPORTED_COUNTRIES:
        supported = ", ".join(SUPPORTED_COUNTRIES)
        raise argparse.ArgumentTypeError(
            f"Country '{value}' is not supported. Choose one of: {supported}."
        )
    return code


def validate_language(value: str) -> str:
    """Validate the --language CLI argument."""
    code = value.strip().lower()
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", code):
        raise argparse.ArgumentTypeError(
            f"Invalid language code '{value}'. Valid examples: de, en, nl, fr, pl, it, es."
        )
    return code


def validate_range(value: str) -> str:
    """Validate the --range CLI argument for Google Trends links."""
    code = value.strip().lower()
    if code not in TRENDS_RANGE_MAP:
        supported = ", ".join(SUPPORTED_RANGES)
        raise argparse.ArgumentTypeError(
            f"Time range '{value}' is not supported. Choose one of: {supported}."
        )
    return code


def validate_max(value: str) -> int:
    """Validate the --max CLI argument as a positive integer."""
    try:
        number = int(value)
    except ValueError as err:
        raise argparse.ArgumentTypeError(
            f"Value for --max '{value}' must be a positive integer."
        ) from err
    if number < 1:
        raise argparse.ArgumentTypeError("Value for --max must be at least 1.")
    return number


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="keyword-research-germany.py",
        description=(
            "Google Suggest keyword research CLI for German and European markets "
            "using only the Python 3 standard library (no API key required). "
            "Supports Google Trends links (--range), real volume and CPC import "
            "from Google Keyword Planner (--import-kp), SEO target page mapping, "
            "and proxy/final priority scoring."
        ),
    )
    parser.add_argument(
        "seed_keywords",
        nargs="*",
        help=(
            "Seed keyword(s), comma-separated for multiple seeds. "
            "Example: 'kaffeevollautomat, espressomaschine'."
        ),
    )
    parser.add_argument(
        "--country",
        default="DE",
        type=validate_country,
        help=(
            "Target country code for Google Suggest gl and Trends geo "
            f"(default: DE; choices: {', '.join(SUPPORTED_COUNTRIES)})."
        ),
    )
    parser.add_argument(
        "--language",
        default=None,
        type=validate_language,
        help=(
            "Language code for Google Suggest hl. Automatically follows --country "
            "(DE/AT/CH->de, NL->nl, FR->fr, PL->pl, IT->it, ES->es, GB->en) "
            "and can be overridden manually."
        ),
    )
    parser.add_argument(
        "--range",
        default=DEFAULT_TIME_RANGE,
        type=validate_range,
        help=(
            "Time range for the Google Trends comparison link "
            f"(default: {DEFAULT_TIME_RANGE}; choices: {', '.join(SUPPORTED_RANGES)}). "
            "Autocomplete has no historical data; inspect trend direction in Trends."
        ),
    )
    parser.add_argument(
        "--import-kp",
        metavar="CSV_FILE",
        default=None,
        help=(
            "Import a Google Keyword Planner CSV export to populate real_volume, "
            "cpc_low, and cpc_high (supports comma/semicolon/tab delimiters and "
            "EN/ID/DE headers)."
        ),
    )
    parser.add_argument(
        "--max",
        default=DEFAULT_MAX_TABLE_ROWS,
        type=validate_max,
        metavar="N",
        help=(
            "Maximum number of rows displayed in the terminal table "
            f"(default: {DEFAULT_MAX_TABLE_ROWS})."
        ),
    )
    parser.add_argument(
        "--out",
        metavar="CSV_FILE",
        help=(
            "Save all unique keyword results to a UTF-8 CSV file "
            f"(columns: {', '.join(CSV_COLUMNS)})."
        ),
    )
    parser.add_argument(
        "--no-alphabet",
        action="store_true",
        help="Disable a-z alphabet expansion on seed keywords.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run offline self-tests without network access and exit.",
    )
    return parser


def run_self_test() -> bool:
    """Run offline self-tests covering all core logic without network access.

    Verifies:
    - 5-class intent classification (German + English), word boundaries, and tie priority
    - SEO target_page mapping for all 5 intent classes
    - Normalization, deduplication, frequency, avg_position, and seed tracking
    - Proxy score (0-100) and final priority score (long tail, intent weight, real volume)
    - Default country-to-language mapping, --range, and CLI argument overrides
    - Mapping --range to Google Trends date parameters and building Trends links
    - Query expansion including current/next year and German seasonal phrases
    - Google Keyword Planner CSV parser (EN/ID/DE headers, delimiters, metadata, UTF-16)
    - KP merge logic, data honesty (no guessed CPC), and data_source values
    - Mock JSON parsing, terminal table, SEO summary, and 13-column CSV output
    """
    all_passed = True
    passed_count = 0
    total_count = 0

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal all_passed, passed_count, total_count
        total_count += 1
        if condition:
            passed_count += 1
            print(f"[PASS] {name}")
        else:
            all_passed = False
            info = f" ({detail})" if detail else ""
            print(f"[FAIL] {name}{info}")

    print("Running offline self-test for keyword-research-germany.py...")

    # 1. Test 5-class intent classification (German + English + word boundaries + priority).
    intent_cases: list[tuple[str, str]] = [
        # Transactional (German)
        ("kaffeevollautomat kaufen", "transactional"),
        ("kaffeevollautomat preis", "transactional"),
        ("kaffeevollautomat online bestellen", "transactional"),
        ("kaffeevollautomat shop berlin", "transactional"),
        ("kaffeevollautomat onlineshop", "transactional"),
        ("kaffeevollautomat angebot media markt", "transactional"),
        ("kaffeevollautomat günstig", "transactional"),
        ("kaffeevollautomat günstige modelle", "transactional"),
        ("kaffeevollautomat rabatt", "transactional"),
        # Transactional (English)
        ("buy espresso machine uk", "transactional"),
        ("espresso machine price", "transactional"),
        ("cheap espresso machine", "transactional"),
        ("order coffee beans online", "transactional"),
        ("espresso machine deal", "transactional"),
        # Local (German + English)
        ("kaffeerösterei in der nähe", "local"),
        ("espresso reparatur in der nähe", "local"),
        ("coffee roaster near me", "local"),
        ("espresso machine repair near me", "local"),
        # Consideration (German)
        ("beste kaffeevollautomat 2026", "consideration"),
        ("besten kaffeevollautomaten im überblick", "consideration"),
        ("kaffeevollautomat test stiftung warentest", "consideration"),
        ("kaffeevollautomat vergleich", "consideration"),
        ("kaffeevollautomat erfahrungen", "consideration"),
        ("kaffeevollautomat bewertung", "consideration"),
        ("kaffeevollautomat alternative zu jura", "consideration"),
        # Consideration (English)
        ("best espresso machine 2026", "consideration"),
        ("espresso machine review", "consideration"),
        ("espresso vs filter coffee", "consideration"),
        ("espresso vs. drip coffee", "consideration"),
        ("nespresso alternative pods", "consideration"),
        # Informational (German)
        ("wie kaffeevollautomat reinigen", "informational"),
        ("was ist ein kaffeevollautomat", "informational"),
        ("warum kaffeevollautomat entkalken", "informational"),
        ("kaffeevollautomat anleitung", "informational"),
        ("kaffeevollautomat bedienungsanleitung", "informational"),
        ("kaffeevollautomat erklärung mahlgrad", "informational"),
        # Informational (English)
        ("how to clean espresso machine", "informational"),
        ("what is a burr grinder", "informational"),
        ("why espresso tastes sour", "informational"),
        ("espresso extraction guide", "informational"),
        # General & word-boundary checks (prevent partial-word false positives)
        ("kaffeevollautomat siemens", "general"),
        ("waschmaschine siemens", "general"),
        ("wien hotel zentrum", "general"),
        ("workshop berlin", "general"),
        ("idealo kaffeevollautomat", "general"),
        ("whatsapp web login", "general"),
        ("latest coffee trends", "general"),
        ("border collie welpen", "general"),
        ("showroom münchen", "general"),
        ("preview kaffee messe", "general"),
        # Multi-match priority: transactional > local > consideration > informational
        ("kaffeevollautomat kaufen in der nähe", "transactional"),
        ("buy coffee beans near me", "transactional"),
        ("beste kaffeevollautomat kaufen", "transactional"),
        ("best espresso machine price", "transactional"),
        ("best coffee shop review near me", "transactional"),
        ("how to buy cheap espresso machine", "transactional"),
        ("beste bäckerei in der nähe", "local"),
        ("best coffee cafe review near me", "local"),
        ("wo kaffee in der nähe", "local"),
        ("how to find coffee roaster near me", "local"),
        ("wie beste kaffeevollautomat test", "consideration"),
        ("what is the best espresso machine review", "consideration"),
    ]
    intent_failures = [
        f"'{kw}' -> got '{classify_intent(kw)}', expected '{expected}'"
        for kw, expected in intent_cases
        if classify_intent(kw) != expected
    ]
    check(
        "5-class intent classification (German + English), word boundaries, and priority",
        len(intent_failures) == 0,
        "; ".join(intent_failures),
    )

    # 2. Test target_page mapping for each intent class.
    expected_pages = {
        "transactional": "product/pricing page",
        "consideration": "comparison/review page",
        "informational": "guide article",
        "local": "location page",
        "general": "category/topic page",
    }
    page_failures = [
        f"{cls} -> got '{resolve_target_page(cls)}', expected '{target}'"
        for cls, target in expected_pages.items()
        if resolve_target_page(cls) != target
    ]
    check(
        "SEO target_page mapping for all 5 intent classes",
        len(page_failures) == 0
        and resolve_target_page("unknown_intent") == "category/topic page",
        "; ".join(page_failures),
    )

    # 3. Test normalization, deduplication, frequency, avg_position, and origin seeds.
    mock_observations = [
        SuggestionObservation("Kaffeevollautomat Kaufen", "kaffeevollautomat", 1),
        SuggestionObservation("  kaffeevollautomat   kaufen ", "kaffeevollautomat", 2),
        SuggestionObservation("kaffeevollautomat kaufen", "espressomaschine", 3),
        SuggestionObservation("kaffeevollautomat günstig online kaufen", "kaffeevollautomat", 1),
        SuggestionObservation("kaffeevollautomat günstig online kaufen", "kaffeevollautomat", 2),
        SuggestionObservation("kaffee in der nähe", "kaffeevollautomat", 2),
        SuggestionObservation("kaffee in der nähe", "kaffeevollautomat", 4),
        SuggestionObservation("beste kaffeevollautomat", "kaffeevollautomat", 1),
        SuggestionObservation("BESTE  kaffeevollautomat", "kaffeevollautomat", 3),
        SuggestionObservation("wie kaffeevollautomat reinigen", "kaffeevollautomat", 5),
        SuggestionObservation("kaffeevollautomat", "kaffeevollautomat", 1),
        SuggestionObservation("kaffeevollautomat siemens", "kaffeevollautomat", 8),
        SuggestionObservation("   ", "kaffeevollautomat", 1),
        SuggestionObservation("", "kaffeevollautomat", 2),
    ]
    aggregated = aggregate_keywords(mock_observations)
    result_map = {item.keyword: item for item in aggregated}

    dedup_ok = (
        len(aggregated) == 7
        and "kaffeevollautomat kaufen" in result_map
        and result_map["kaffeevollautomat kaufen"].frequency == 3
        and result_map["kaffeevollautomat kaufen"].avg_position == 2.0
        and result_map["kaffeevollautomat kaufen"].seed_keywords
        == ("kaffeevollautomat", "espressomaschine")
        and result_map["kaffeevollautomat kaufen"].target_page == "product/pricing page"
        and result_map["kaffee in der nähe"].frequency == 2
        and result_map["kaffee in der nähe"].avg_position == 3.0
        and result_map["kaffee in der nähe"].target_page == "location page"
        and result_map["beste kaffeevollautomat"].frequency == 2
        and result_map["beste kaffeevollautomat"].avg_position == 2.0
        and all(
            item.data_source == DATA_SOURCE_PROXY
            and item.real_volume == ""
            and item.cpc_low == ""
            and item.cpc_high == ""
            for item in aggregated
        )
    )
    check(
        "Deduplication, normalization, metrics, target_page, and proxy status without KP",
        dedup_ok,
        f"count={len(aggregated)}",
    )

    # 4. Test proxy score: weight sum, 0-100 range, and controlled metric sensitivity.
    weight_sum = FREQUENCY_SCORE_WEIGHT + POSITION_SCORE_WEIGHT + INTENT_SCORE_WEIGHT
    intent_weight_order = (
        INTENT_WEIGHTS["transactional"]
        > INTENT_WEIGHTS["local"]
        > INTENT_WEIGHTS["consideration"]
        > INTENT_WEIGHTS["informational"]
        > INTENT_WEIGHTS["general"]
    )
    all_proxy_valid = all(0.0 <= item.proxy_score <= 100.0 for item in aggregated)
    scores_by_intent = [
        calculate_proxy_score(3, 10, 2.0, cls) for cls in INTENT_ORDER
    ]
    intent_score_order = all(
        scores_by_intent[i] > scores_by_intent[i + 1]
        for i in range(len(scores_by_intent) - 1)
    )
    high_freq_score = calculate_proxy_score(8, 10, 3.0, "consideration")
    low_freq_score = calculate_proxy_score(2, 10, 3.0, "consideration")
    top_pos_score = calculate_proxy_score(3, 10, 1.0, "consideration")
    low_pos_score = calculate_proxy_score(3, 10, 9.0, "consideration")
    extreme_max_score = calculate_proxy_score(50, 50, 1.0, "transactional")
    extreme_min_score = calculate_proxy_score(1, 50, 25.0, "general")

    check(
        "Proxy score in 0-100 range, weight consistency, and metric sensitivity",
        abs(weight_sum - 1.0) < 1e-9
        and intent_weight_order
        and all_proxy_valid
        and intent_score_order
        and high_freq_score > low_freq_score
        and top_pos_score > low_pos_score
        and 0.0 <= extreme_min_score <= extreme_max_score <= 100.0,
        f"intent_scores={scores_by_intent}, extremes=({extreme_min_score}, {extreme_max_score})",
    )

    # 5. Test final priority score: 0-100 range, long tail, intent weights, and sorting.
    all_prio_valid = all(0.0 <= item.priority_score <= 100.0 for item in aggregated)
    sorted_prio_desc = all(
        aggregated[i].priority_score >= aggregated[i + 1].priority_score
        for i in range(len(aggregated) - 1)
    )
    prio_long_tail = calculate_priority_score(
        80.0, "transactional", "kaffeevollautomat günstig kaufen"
    )
    prio_two_words = calculate_priority_score(
        80.0, "transactional", "kaffeevollautomat kaufen"
    )
    prio_one_word = calculate_priority_score(80.0, "transactional", "kaffeevollautomat")
    prio_by_intent = [
        calculate_priority_score(80.0, cls, "beste kaffeevollautomat test")
        for cls in INTENT_ORDER
    ]
    prio_intent_order = all(
        prio_by_intent[i] > prio_by_intent[i + 1]
        for i in range(len(prio_by_intent) - 1)
    )
    vol_norm_high = normalize_real_volume(12100.0, 12100.0)
    vol_norm_mid = normalize_real_volume(1500.0, 12100.0)
    vol_norm_low = normalize_real_volume(100.0, 12100.0)
    vol_norm_zero = normalize_real_volume(0.0, 12100.0)
    prio_extreme_max = calculate_priority_score(
        100.0, "transactional", "kaffeevollautomat online günstig kaufen"
    )
    prio_extreme_min = calculate_priority_score(0.0, "general", "kaffee")

    check(
        "Final priority score: 0-100 range, long-tail bonus (>=3 words), 1-word penalty, and sort",
        all_prio_valid
        and sorted_prio_desc
        and long_tail_factor("a b c") == LONG_TAIL_LONG_FACTOR
        and long_tail_factor("a b") == LONG_TAIL_MEDIUM_FACTOR
        and long_tail_factor("a") == LONG_TAIL_SHORT_FACTOR
        and prio_long_tail > prio_two_words > prio_one_word
        and prio_intent_order
        and vol_norm_high > vol_norm_mid > vol_norm_low > vol_norm_zero == 0.0
        and prio_extreme_min == 0.0
        and prio_extreme_max == 100.0,
        (
            f"lt=({prio_one_word}, {prio_two_words}, {prio_long_tail}), "
            f"intent={prio_by_intent}, extremes=({prio_extreme_min}, {prio_extreme_max})"
        ),
    )

    # 6. Test --range mapping to Trends parameters and Google Trends link generation.
    expected_ranges = {
        "7d": "now 7-d",
        "30d": "today 1-m",
        "90d": "today 3-m",
        "12m": "today 12-m",
        "5y": "today 5-y",
    }
    range_failures = [
        f"{code} -> got '{trends_date_param(code)}', expected '{param}'"
        for code, param in expected_ranges.items()
        if trends_date_param(code) != param
    ]
    seven_keywords = [
        "kaffeevollautomat kaufen",
        "kaffeevollautomat günstig",
        "kaffee in der nähe",
        "beste kaffeevollautomat",
        "wie kaffeevollautomat reinigen",
        "kaffeevollautomat siemens",
        "kaffeevollautomat test",
    ]
    test_link = build_trends_link(seven_keywords, country="DE", time_range="90d")
    link_7d = build_trends_link(["espresso machine"], country="GB", time_range="7d")
    parsed_url = urllib.parse.urlparse(test_link)
    parsed_qs = urllib.parse.parse_qs(parsed_url.query)
    q_terms = parsed_qs.get("q", [""])[0].split(",")
    invalid_range_rejected = False
    try:
        trends_date_param("2y")
    except ValueError:
        invalid_range_rejected = True

    check(
        "Mapping --range to Google Trends date and building link (up to 5 encoded keywords)",
        len(range_failures) == 0
        and invalid_range_rejected
        and parsed_url.scheme == "https"
        and parsed_url.netloc == "trends.google.com"
        and parsed_url.path == "/trends/explore"
        and parsed_qs.get("geo") == ["DE"]
        and parsed_qs.get("date") == ["today 3-m"]
        and len(q_terms) == 5
        and q_terms == seven_keywords[:5]
        and "%2C" in parsed_url.query
        and "geo=GB" in link_7d
        and "date=now%207-d" in link_7d
        and build_trends_link([], country="DE", time_range="12m") == "",
        f"range_failures={range_failures}, link={test_link}",
    )

    # 7. Test 9-country default language map and CLI options (--language/--max/--range/--import-kp).
    expected_lang_map = {
        "DE": "de",
        "AT": "de",
        "CH": "de",
        "NL": "nl",
        "FR": "fr",
        "PL": "pl",
        "IT": "it",
        "ES": "es",
        "GB": "en",
    }
    lang_map_failures = [
        f"{ctry} -> got '{default_language_for_country(ctry)}', expected '{lang}'"
        for ctry, lang in expected_lang_map.items()
        if default_language_for_country(ctry) != lang
    ]
    parser = build_parser()
    args_default = parser.parse_args(["kaffee"])
    args_gb = parser.parse_args(["coffee", "--country", "GB", "--range", "5y"])
    args_override = parser.parse_args(
        [
            "café",
            "--country",
            "CH",
            "--language",
            "fr",
            "--max",
            "25",
            "--range",
            "30d",
            "--import-kp",
            "sample-kp.csv",
        ]
    )
    cli_ok = (
        len(lang_map_failures) == 0
        and set(SUPPORTED_COUNTRIES) == set(expected_lang_map.keys())
        and args_default.country == "DE"
        and args_default.range == "12m"
        and args_default.import_kp is None
        and resolve_language(args_default.country, args_default.language) == "de"
        and args_default.max == 100
        and resolve_language(args_gb.country, args_gb.language) == "en"
        and args_gb.range == "5y"
        and resolve_language(args_override.country, args_override.language) == "fr"
        and args_override.max == 25
        and args_override.range == "30d"
        and args_override.import_kp == "sample-kp.csv"
    )
    check(
        "9-country language mapping and CLI arguments (--language/--max/--range/--import-kp)",
        cli_ok,
        "; ".join(lang_map_failures) if lang_map_failures else "CLI argument mismatch",
    )

    # 8. Test offline query expansion (including current/next year and DE seasons).
    test_year = 2026
    de_queries = build_query_list(
        ["kaffee"], language="de", no_alphabet=False, reference_year=test_year
    )
    de_texts = {item.query for item in de_queries}
    de_ok = (
        len(de_queries) == 1 + 26 + 17 + 2 + 2
        and "kaffee a" in de_texts
        and "kaffee z" in de_texts
        and "wie kaffee" in de_texts
        and "besten kaffee" in de_texts
        and "kaffee günstig" in de_texts
        and "kaffee bewertung" in de_texts
        and "kaffee anleitung" in de_texts
        and "kaffee in der nähe" in de_texts
        and "kaffee 2026" in de_texts
        and "kaffee 2027" in de_texts
        and "kaffee im winter" in de_texts
        and "kaffee im sommer" in de_texts
    )
    check(
        "German ('de') query expansion: seed + 26 alphabet + 17 intent + 2 year + 2 season",
        de_ok,
        f"count={len(de_queries)}",
    )

    en_queries = build_query_list(
        ["coffee"], language="en", no_alphabet=False, reference_year=test_year
    )
    en_texts = {item.query for item in en_queries}
    en_ok = (
        len(en_queries) == 1 + 26 + 10 + 2
        and "coffee a" in en_texts
        and "how coffee" in en_texts
        and "best coffee" in en_texts
        and "buy coffee" in en_texts
        and "cheap coffee" in en_texts
        and "coffee price" in en_texts
        and "coffee review" in en_texts
        and "coffee vs" in en_texts
        and "coffee near me" in en_texts
        and "coffee 2026" in en_texts
        and "coffee 2027" in en_texts
        and "coffee im winter" not in en_texts
        and "coffee im sommer" not in en_texts
    )
    check(
        "English ('en') query expansion: seed + 26 alphabet + 10 intent + 2 year (no DE seasons)",
        en_ok,
        f"count={len(en_queries)}",
    )

    de_no_alpha = build_query_list(
        ["kaffee"], language="de", no_alphabet=True, reference_year=test_year
    )
    nl_queries = build_query_list(
        ["koffie"], language="nl", no_alphabet=False, reference_year=test_year
    )
    fr_no_alpha = build_query_list(
        ["café"], language="fr", no_alphabet=True, reference_year=test_year
    )
    check(
        "--no-alphabet option and other languages (keeps year triggers, excludes DE seasons)",
        len(de_no_alpha) == 1 + 17 + 2 + 2
        and len(nl_queries) == 1 + 26 + 2
        and [q.query for q in fr_no_alpha] == ["café", "café 2026", "café 2027"],
        (
            f"de_no_alpha={len(de_no_alpha)}, "
            f"nl={len(nl_queries)}, fr_no_alpha={[q.query for q in fr_no_alpha]}"
        ),
    )

    # 9. Test Keyword Planner CSV parser with 3 language variants (EN/TSV, ID/CSV, DE/semicolon).
    csv_kp_en_tab = (
        "Keyword Stats 2026-12-01 at 10_00_00\n"
        "December 1, 2025 - November 30, 2026\n"
        "Keyword\tCurrency\tAvg. monthly searches\tCompetition\t"
        "Top of page bid (low range)\tTop of page bid (high range)\n"
        "Kaffeevollautomat Kaufen\tEUR\t12,100\tHigh\t0.45\t1.85\n"
        "beste kaffeevollautomat\tEUR\t1K – 10K\tMedium\t0.30\t1.10\n"
        "wie kaffeevollautomat reinigen\tEUR\t2,400\tLow\t—\t—\n"
        "kaffeevollautomat siemens\tEUR\t-\t-\t-\t-\n"
    )
    csv_kp_id_comma = (
        "Statistik Kata Kunci 2026-12-01\n"
        "1 Des 2025 - 30 Nov 2026\n"
        "Kata kunci,Mata uang,Rata-rata penelusuran bulanan,Persaingan,"
        "Tawaran bagian atas halaman (rentang rendah),"
        "Tawaran bagian atas halaman (rentang tinggi)\n"
        '"kaffeevollautomat kaufen",IDR,"12.100",Tinggi,"Rp 7.500,50","Rp 28.000,00"\n'
        '"kaffee in der nähe",IDR,"1.000 - 10.000",Sedang,"4.200","15.500"\n'
    )
    csv_kp_de_semicolon = (
        "\ufeffKeyword-Statistiken 2026-12-01 um 10:00\n"
        "1. Dez. 2025 - 30. Nov. 2026\n"
        "Suchbegriff;Währung;Durchschnittliche monatliche Suchanfragen;Wettbewerb;"
        "Gebot für obere Positionen (niedriger Bereich);"
        "Gebot für obere Positionen (hoher Bereich)\n"
        "kaffeevollautomat günstig online kaufen;EUR;4.400;Hoch;0,52 €;2,10 €\n"
        "kaffeevollautomat;EUR;49.500;Hoch;0,65 €;2,40 €\n"
    )
    kp_en = parse_keyword_planner_csv(csv_kp_en_tab)
    kp_id = parse_keyword_planner_csv(csv_kp_id_comma)
    kp_de = parse_keyword_planner_csv(csv_kp_de_semicolon)
    kp_utf16 = parse_keyword_planner_csv(
        _decode_kp_csv_bytes(csv_kp_en_tab.encode("utf-16"))
    )

    invalid_header_rejected = False
    try:
        parse_keyword_planner_csv("ColA,ColB\n1,2\n")
    except ValueError:
        invalid_header_rejected = True

    kp_parser_ok = (
        # English (tab + metadata)
        "kaffeevollautomat kaufen" in kp_en
        and kp_en["kaffeevollautomat kaufen"].real_volume == "12100"
        and kp_en["kaffeevollautomat kaufen"].numeric_volume == 12100.0
        and kp_en["kaffeevollautomat kaufen"].cpc_low == "0.45"
        and kp_en["kaffeevollautomat kaufen"].cpc_high == "1.85"
        and kp_en["beste kaffeevollautomat"].real_volume == "1K - 10K"
        and kp_en["beste kaffeevollautomat"].numeric_volume is not None
        and 3000.0 < kp_en["beste kaffeevollautomat"].numeric_volume < 3300.0
        and kp_en["wie kaffeevollautomat reinigen"].real_volume == "2400"
        and kp_en["wie kaffeevollautomat reinigen"].cpc_low == ""
        and kp_en["wie kaffeevollautomat reinigen"].cpc_high == ""
        and not kp_en["kaffeevollautomat siemens"].has_data
        # Indonesian (comma + metadata + Rp)
        and kp_id["kaffeevollautomat kaufen"].real_volume == "12100"
        and kp_id["kaffeevollautomat kaufen"].cpc_low == "7500.50"
        and kp_id["kaffeevollautomat kaufen"].cpc_high == "28000.00"
        and kp_id["kaffee in der nähe"].real_volume == "1.000 - 10.000"
        and kp_id["kaffee in der nähe"].cpc_low == "4200.00"
        and kp_id["kaffee in der nähe"].cpc_high == "15500.00"
        # German (semicolon + BOM + metadata + € + umlaut)
        and kp_de["kaffeevollautomat günstig online kaufen"].real_volume == "4400"
        and kp_de["kaffeevollautomat günstig online kaufen"].cpc_low == "0.52"
        and kp_de["kaffeevollautomat günstig online kaufen"].cpc_high == "2.10"
        and kp_de["kaffeevollautomat"].real_volume == "49500"
        and kp_de["kaffeevollautomat"].cpc_low == "0.65"
        and kp_de["kaffeevollautomat"].cpc_high == "2.40"
        # UTF-16 BOM decode and rejection of invalid headers
        and kp_utf16 == kp_en
        and invalid_header_rejected
    )
    check(
        "Keyword Planner CSV parser (EN/tab, ID/comma, DE/semicolon, metadata, UTF-16 BOM)",
        kp_parser_ok,
        f"en={list(kp_en.keys())}, id={list(kp_id.keys())}, de={list(kp_de.keys())}",
    )

    # 10. Test merging Keyword Planner data into results and data_source honesty.
    merged_with_kp = merge_keyword_planner_data(aggregated, kp_en)
    kp_map = {item.keyword: item for item in merged_with_kp}
    sorted_with_kp = all(
        merged_with_kp[i].priority_score >= merged_with_kp[i + 1].priority_score
        for i in range(len(merged_with_kp) - 1)
    )
    kp_source_count = sum(
        1 for item in merged_with_kp if item.data_source == DATA_SOURCE_KP
    )
    # Verify normalized real volume affects priority_score for equal intent.
    kp_volume_compare = {
        "kaffeevollautomat kaufen": KeywordPlannerEntry(
            keyword="kaffeevollautomat kaufen",
            real_volume="20000",
            numeric_volume=20000.0,
        ),
        "kaffeevollautomat günstig online kaufen": KeywordPlannerEntry(
            keyword="kaffeevollautomat günstig online kaufen",
            real_volume="50",
            numeric_volume=50.0,
        ),
    }
    volume_test_results = merge_keyword_planner_data(aggregated, kp_volume_compare)
    volume_test_map = {item.keyword: item for item in volume_test_results}
    high_vol_wins = (
        volume_test_map["kaffeevollautomat kaufen"].priority_score
        > volume_test_map["kaffeevollautomat günstig online kaufen"].priority_score
    )
    # Verify alternative German header variants (auf der Seite / Durchschn.).
    de_header_variants = (
        _identify_column_role("Durchschn. Suchanfragen pro Monat") == "volume"
        and _identify_column_role(
            "Gebot für obere Positionen auf der Seite (niedriger Bereich)"
        )
        == "cpc_low"
        and _identify_column_role(
            "Gebot für obere Positionen auf der Seite (hoher Bereich)"
        )
        == "cpc_high"
    )
    kp_merge_ok = (
        len(merged_with_kp) == len(aggregated)
        and sorted_with_kp
        and kp_source_count == 3
        and high_vol_wins
        and de_header_variants
        and all(0.0 <= item.priority_score <= 100.0 for item in merged_with_kp)
        and kp_map["kaffeevollautomat kaufen"].data_source == DATA_SOURCE_KP
        and kp_map["kaffeevollautomat kaufen"].real_volume == "12100"
        and kp_map["kaffeevollautomat kaufen"].cpc_low == "0.45"
        and kp_map["kaffeevollautomat kaufen"].cpc_high == "1.85"
        and kp_map["beste kaffeevollautomat"].data_source == DATA_SOURCE_KP
        and kp_map["beste kaffeevollautomat"].real_volume == "1K - 10K"
        and kp_map["wie kaffeevollautomat reinigen"].data_source == DATA_SOURCE_KP
        and kp_map["wie kaffeevollautomat reinigen"].cpc_low == ""
        and kp_map["wie kaffeevollautomat reinigen"].cpc_high == ""
        # Unmatched keywords or all-dash rows must stay 'proxy' with blank fields.
        and kp_map["kaffee in der nähe"].data_source == DATA_SOURCE_PROXY
        and kp_map["kaffee in der nähe"].real_volume == ""
        and kp_map["kaffee in der nähe"].cpc_low == ""
        and kp_map["kaffeevollautomat siemens"].data_source == DATA_SOURCE_PROXY
        and kp_map["kaffeevollautomat siemens"].real_volume == ""
        and kp_map["kaffeevollautomat siemens"].cpc_high == ""
    )
    check(
        "Normalized Keyword Planner merge, data_source values, and no estimated CPC",
        kp_merge_ok,
        f"kp_matched={kp_source_count}, sorted={sorted_with_kp}, high_vol_wins={high_vol_wins}",
    )

    # 11. Test mock JSON parsing, comma-separated seeds, tables, SEO summary, and 13-column CSV.
    sample_json = json.dumps(
        ["kaffee", ["kaffee günstig kaufen", "kaffeevollautomat größe", "kaffee süß"]]
    )
    parsed_suggestions = parse_suggest_response(sample_json)
    parsed_seeds = parse_seed_keywords(
        ["kaffeevollautomat,", "espresso", "maschine,", "kaffeevollautomat"]
    )

    csv_trends_link = build_trends_link(
        [item.keyword for item in merged_with_kp[:MAX_TRENDS_KEYWORDS]],
        country="DE",
        time_range="12m",
    )
    proxy_table = format_table(aggregated, max_rows=2)
    kp_table = format_table(merged_with_kp, max_rows=3)
    summary_text = format_summary(
        merged_with_kp,
        stats=RequestStats(
            planned_total=10,
            processed_total=10,
            succeeded=9,
            failed=1,
            raw_suggestions_total=len(mock_observations),
        ),
        country="DE",
        language="de",
        time_range="12m",
        trends_link=csv_trends_link,
        kp_import_file="mock-kp.csv",
        kp_total_rows=len(kp_en),
    )
    csv_buffer = io.StringIO()
    write_csv(merged_with_kp, csv_buffer, trends_link=csv_trends_link)
    csv_rows = list(csv.reader(io.StringIO(csv_buffer.getvalue())))
    idx_trends = CSV_COLUMNS.index("trends_link")
    idx_source = CSV_COLUMNS.index("data_source")
    idx_page = CSV_COLUMNS.index("target_page")
    idx_prio = CSV_COLUMNS.index("priority_score")
    idx_proxy = CSV_COLUMNS.index("proxy_score")

    output_ok = (
        parsed_suggestions
        == ["kaffee günstig kaufen", "kaffeevollautomat größe", "kaffee süß"]
        and parsed_seeds == ["kaffeevollautomat", "espresso maschine"]
        and "Priority Score" in proxy_table
        and "Proxy Score" in proxy_table
        and "limited by --max 2" in proxy_table
        and "Real Vol" in kp_table
        and "CPC" in kp_table
        and "Matched with KP data      : 3 of 7 keywords" in summary_text
        and csv_trends_link in summary_text
        and "SEO Recommendations & Target Page Map:" in summary_text
        and "Anti-cannibalization (One Intent, One Page)" in summary_text
        and "First-hand experience proof" in summary_text
        and "product/pricing page" in summary_text
        and "Top 10 Transactional" in summary_text
        and "Top 10 Consideration" in summary_text
        and "Requests succeeded   : 9" in summary_text
        and "Requests failed      : 1" in summary_text
        and tuple(csv_rows[0]) == CSV_COLUMNS
        and len(csv_rows) == 1 + len(merged_with_kp)
        and csv_rows[1][idx_trends] == csv_trends_link
        and all(row[idx_trends] == "" for row in csv_rows[2:])
        and csv_rows[1][idx_prio] == f"{merged_with_kp[0].priority_score:.1f}"
        and csv_rows[1][idx_proxy] == f"{merged_with_kp[0].proxy_score:.1f}"
        and all(
            row[idx_source] in (DATA_SOURCE_KP, DATA_SOURCE_PROXY)
            for row in csv_rows[1:]
        )
        and all(
            row[idx_page] in INTENT_TARGET_PAGE.values()
            for row in csv_rows[1:]
        )
    )
    check(
        "Mock JSON (ä/ö/ü/ß), tables, SEO summary + Trends + KP, and 13-column CSV",
        output_ok,
        f"csv_header={csv_rows[0] if csv_rows else []}",
    )

    final_status = "PASSED" if all_passed else "FAILED"
    print(f"Self-test summary: {passed_count}/{total_count} checks {final_status}.")
    return all_passed


def main(argv: Sequence[str] | None = None) -> int:
    """Main CLI entry point."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return 0 if run_self_test() else 1

    seed_list = parse_seed_keywords(args.seed_keywords)
    if not seed_list:
        parser.error(
            "Provide at least one seed keyword (or use --self-test for offline tests)."
        )

    kp_data: dict[str, KeywordPlannerEntry] | None = None
    if args.import_kp:
        try:
            kp_data = load_keyword_planner_file(args.import_kp)
        except (OSError, ValueError) as err:
            print(
                f"[Error] Failed to load Keyword Planner file '{args.import_kp}': {err}",
                file=sys.stderr,
            )
            return 1

    active_language = resolve_language(args.country, args.language)
    year_triggers = build_year_triggers()
    query_list = build_query_list(
        seed_list,
        language=active_language,
        no_alphabet=args.no_alphabet,
    )

    primary_lang = primary_language_code(active_language)
    expansion_parts: list[str] = []
    if not args.no_alphabet:
        expansion_parts.append("alphabet a-z")
    if primary_lang in ("de", "en"):
        expansion_parts.append(f"'{primary_lang}' intent triggers")
    expansion_parts.append(f"years ({'/'.join(year_triggers)})")
    if primary_lang == "de":
        expansion_parts.append("'de' seasons")
    expansion_info = " + ".join(expansion_parts)
    kp_info = f" | import_kp={len(kp_data)} entries" if kp_data is not None else ""

    print(
        f"Starting keyword research: seeds={', '.join(seed_list)} | "
        f"country={args.country} | language={active_language} | "
        f"range={args.range} | expansion={expansion_info} | "
        f"total queries={len(query_list)}{kp_info}",
        file=sys.stderr,
    )

    all_observations, stats = collect_suggestions(
        query_list,
        country=args.country,
        language=active_language,
        delay_seconds=REQUEST_DELAY_SECONDS,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    results = aggregate_keywords(all_observations, kp_data=kp_data)
    trends_link = build_trends_link(
        [item.keyword for item in results[:MAX_TRENDS_KEYWORDS]],
        country=args.country,
        time_range=args.range,
    )

    print(format_table(results, max_rows=args.max))
    print()
    print(
        format_summary(
            results,
            stats=stats,
            country=args.country,
            language=active_language,
            time_range=args.range,
            trends_link=trends_link,
            kp_import_file=args.import_kp,
            kp_total_rows=len(kp_data) if kp_data is not None else None,
        )
    )

    if args.out:
        try:
            csv_path = save_csv(results, args.out, trends_link=trends_link)
            partial_note = " (partial)" if stats.interrupted_by_user else ""
            print(
                f"\nResults saved to CSV{partial_note}: {csv_path} "
                f"({len(results)} unique keyword rows).",
                file=sys.stderr,
            )
        except OSError as err:
            print(
                f"\n[Error] Failed to save CSV '{args.out}': {err}",
                file=sys.stderr,
            )
            return 1

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n[Info] Interrupted by user (Ctrl+C).", file=sys.stderr)
        raise SystemExit(130)
