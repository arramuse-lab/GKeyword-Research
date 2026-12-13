#!/usr/bin/env python3
"""Alat riset kata kunci Google Suggest komprehensif untuk region Jerman dan Eropa.

Skrip ini mengambil saran autocomplete dari endpoint publik Google Suggest
(tanpa API key, hanya menggunakan standard library Python 3), melakukan
ekspansi alfabet a-z, pemicu intent bahasa Jerman/Inggris, serta pemicu
tahun/musim, mengelompokkan 5 kelas intent dengan batas kata, memetakan halaman
target SEO, mendukung impor volume & CPC asli dari CSV Google Keyword Planner,
membuat tautan perbandingan Google Trends sesuai rentang waktu, menghitung skor
proksi (bukan volume asli) dan skor prioritas akhir 0-100, menampilkan tabel &
ringkasan berbahasa Indonesia di terminal, serta opsional mengekspor CSV.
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
# Konfigurasi Jaringan, Region, & Google Trends
# ============================================================================
ENDPOINT_SUGGEST = "https://suggestqueries.google.com/complete/search"
ENDPOINT_TRENDS = "https://trends.google.com/trends/explore"
TIMEOUT_REQUEST_DETIK: float = 10.0
JEDA_REQUEST_DETIK: float = 0.3
MAKS_BARIS_TABEL_DEFAULT: int = 100
MAKS_KATA_TRENDS: int = 5
RENTANG_DEFAULT: str = "12m"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) "
    "Gecko/20100101 Firefox/128.0"
)

# Pemetaan rentang waktu CLI ke parameter `date` Google Trends.
PETA_RENTANG_TRENDS: dict[str, str] = {
    "7d": "now 7-d",
    "30d": "today 1-m",
    "90d": "today 3-m",
    "12m": "today 12-m",
    "5y": "today 5-y",
}
RENTANG_DIDUKUNG: tuple[str, ...] = tuple(PETA_RENTANG_TRENDS.keys())

# Pemetaan negara target (gl) ke bahasa default Google Suggest (hl).
BAHASA_DEFAULT_NEGARA: dict[str, str] = {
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
NEGARA_DIDUKUNG: tuple[str, ...] = tuple(BAHASA_DEFAULT_NEGARA.keys())

# ============================================================================
# Konstanta Bobot Skor Proksi Prioritas (Rentang 0 - 100)
# PENTING: Skor ini adalah PROKSI prioritas dari sinyal Google Suggest,
# BUKAN angka volume pencarian bulanan asli.
# ============================================================================
BOBOT_SKOR_FREKUENSI: float = 0.45
BOBOT_SKOR_POSISI: float = 0.25
BOBOT_SKOR_INTENT: float = 0.30

# Bobot per kelas intent (skala 0.0 - 1.0):
# transaksional tertinggi, diikuti lokal, pertimbangan, informasional, umum.
BOBOT_INTENT: dict[str, float] = {
    "transaksional": 1.00,
    "lokal": 0.85,
    "pertimbangan": 0.70,
    "informasional": 0.45,
    "umum": 0.25,
}
URUTAN_INTENT: tuple[str, ...] = (
    "transaksional",
    "lokal",
    "pertimbangan",
    "informasional",
    "umum",
)

# Pemetaan kelas intent ke jenis halaman target SEO (satu intent satu halaman).
HALAMAN_TARGET_INTENT: dict[str, str] = {
    "transaksional": "halaman produk/harga",
    "pertimbangan": "halaman perbandingan/review",
    "informasional": "artikel panduan",
    "lokal": "halaman lokasi",
    "umum": "halaman kategori/topik",
}

# Parameter referensi normalisasi skor proksi.
POSISI_SARAN_MAKSIMUM_REFERENSI: int = 10
FREKUENSI_REFERENSI_MINIMUM: int = 5

# ============================================================================
# Konstanta Skor Prioritas Akhir SEO (Rentang 0 - 100)
# Rumus:
#   skor_prioritas = (skor_dasar * BOBOT_INTENT[intent] * faktor_long_tail)
#                    / FAKTOR_NORMALISASI_PRIORITAS
# di mana:
#   - skor_dasar = volume asli ternormalisasi logaritmik (0-100) bila tersedia
#     dari impor Google Keyword Planner, atau skor_proksi bila tidak tersedia.
#   - faktor_long_tail: bonus untuk >= 3 kata, netral 2 kata, penalti 1 kata.
#   - FAKTOR_NORMALISASI_PRIORITAS memastikan rentang akhir selalu 0.0 - 100.0
#     tanpa pemotongan/saturasi prematur di skor puncak.
# ============================================================================
VOLUME_REFERENSI_MINIMUM: float = 1000.0
BATAS_KATA_LONG_TAIL: int = 3
FAKTOR_LONG_TAIL_PENDEK: float = 0.75   # 1 kata (penalti: head term kompetitif)
FAKTOR_LONG_TAIL_SEDANG: float = 1.00   # 2 kata (netral)
FAKTOR_LONG_TAIL_PANJANG: float = 1.20  # >= 3 kata (bonus peluang long tail)
FAKTOR_NORMALISASI_PRIORITAS: float = (
    max(BOBOT_INTENT.values()) * FAKTOR_LONG_TAIL_PANJANG
)

# Konstanta sumber data & parser impor Google Keyword Planner.
SUMBER_DATA_PROKSI: str = "proksi"
SUMBER_DATA_KP: str = "keyword-planner"
PEMISAH_CSV_KP_KANDIDAT: tuple[str, ...] = ("\t", ";", ",")

# ============================================================================
# Kata Pemicu Intent & Musim untuk Ekspansi Kueri
# Catatan: Bahasa selain Jerman ('de') dan Inggris ('en') menggunakan ekspansi
# alfabet a-z + pemicu tahun berjalan/berikutnya (tanpa pemicu intent khusus).
# ============================================================================
PEMICU_PREFIKS_DE: tuple[str, ...] = (
    "wie",
    "was",
    "warum",
    "wo",
    "wann",
    "welche",
    "beste",
    "besten",
)
PEMICU_SUFIKS_DE: tuple[str, ...] = (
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
PEMICU_MUSIM_DE: tuple[str, ...] = (
    "im winter",
    "im sommer",
)

PEMICU_PREFIKS_EN: tuple[str, ...] = (
    "how",
    "what",
    "why",
    "best",
    "buy",
    "cheap",
)
PEMICU_SUFIKS_EN: tuple[str, ...] = (
    "price",
    "review",
    "vs",
    "near me",
)

# ============================================================================
# Pola Regex Klasifikasi 5 Kelas Intent (Memakai Batas Kata \b)
# Urutan prioritas bila cocok lebih dari satu kelas:
# 1. transaksional -> 2. lokal -> 3. pertimbangan -> 4. informasional -> 5. umum
# ============================================================================
_POLA_TRANSAKSIONAL = re.compile(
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

_POLA_LOKAL = re.compile(
    r"\b(?:"
    r"in\s+(?:der|meiner)\s+(?:nähe|naehe)|"
    r"near\s+me"
    r")\b",
    re.IGNORECASE,
)

_POLA_PERTIMBANGAN = re.compile(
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

_POLA_INFORMASIONAL = re.compile(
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

KOLOM_CSV: tuple[str, ...] = (
    "kata_kunci",
    "intent",
    "halaman_target",
    "skor_prioritas",
    "skor_proksi",
    "frekuensi",
    "posisi_rata_rata",
    "volume_asli",
    "cpc_rendah",
    "cpc_tinggi",
    "sumber_data",
    "kata_benih",
    "tautan_trends",
)


@dataclass(frozen=True)
class KueriRiset:
    """Satu kueri ekspansi beserta kata benih asalnya."""

    kueri: str
    kata_benih: str


@dataclass(frozen=True)
class ObservasiSaran:
    """Satu kemunculan saran dari Google Suggest beserta asal dan posisinya."""

    kata_kunci: str
    kata_benih: str
    posisi: int


@dataclass(frozen=True)
class StatistikRequest:
    """Statistik eksekusi permintaan ke endpoint Google Suggest."""

    total_direncanakan: int
    total_diproses: int
    berhasil: int
    gagal: int
    total_saran_mentah: int
    terhenti_pengguna: bool = False


@dataclass(frozen=True)
class DataKeywordPlanner:
    """Data asli volume dan CPC dari impor CSV Google Keyword Planner."""

    kata_kunci: str
    volume_asli: str = ""
    volume_numerik: float | None = None
    cpc_rendah: str = ""
    cpc_tinggi: str = ""

    @property
    def ada_data(self) -> bool:
        """True bila minimal satu metrik asli (volume atau CPC) terisi."""
        return bool(self.volume_asli or self.cpc_rendah or self.cpc_tinggi)


@dataclass(frozen=True)
class HasilKataKunci:
    """Representasi satu kata kunci unik beserta metrik, data KP, dan skor SEO."""

    kata_kunci: str
    intent: str
    halaman_target: str
    skor_prioritas: float
    skor_proksi: float
    frekuensi: int
    posisi_rata_rata: float
    kata_benih: tuple[str, ...]
    volume_asli: str = ""
    cpc_rendah: str = ""
    cpc_tinggi: str = ""
    sumber_data: str = SUMBER_DATA_PROKSI


def normalisasi_kata_kunci(teks: str) -> str:
    """Membersihkan spasi berlebih dan menyeragamkan huruf menjadi huruf kecil."""
    return re.sub(r"\s+", " ", teks.strip()).lower()


def kode_bahasa_utama(bahasa: str) -> str:
    """Mengambil kode bahasa utama 2 huruf (misalnya 'de' dari 'de-AT')."""
    return bahasa.strip().lower().split("-")[0].split("_")[0]


def bahasa_default_negara(negara: str) -> str:
    """Mengembalikan kode bahasa default Google Suggest untuk kode negara target.

    Args:
        negara: Kode negara ISO 2 huruf yang didukung (misalnya 'DE', 'GB').

    Returns:
        Kode bahasa default 2 huruf (misalnya 'de', 'en', 'nl').

    Raises:
        ValueError: Jika kode negara tidak termasuk daftar yang didukung.
    """
    kode = negara.strip().upper()
    if kode not in BAHASA_DEFAULT_NEGARA:
        daftar = ", ".join(NEGARA_DIDUKUNG)
        raise ValueError(
            f"Negara '{negara}' tidak didukung. Pilih salah satu: {daftar}."
        )
    return BAHASA_DEFAULT_NEGARA[kode]


def tentukan_bahasa(negara: str, bahasa_override: str | None = None) -> str:
    """Menentukan kode bahasa aktif dari argumen --bahasa atau default negara."""
    if bahasa_override is not None and bahasa_override.strip():
        return bahasa_override.strip().lower()
    return bahasa_default_negara(negara)


def klasifikasi_intent(kata_kunci: str) -> str:
    """Mengelompokkan intent pencarian menjadi 5 kelas menggunakan batas kata.

    Urutan prioritas bila cocok lebih dari satu kelas:
    1. transaksional
    2. lokal
    3. pertimbangan
    4. informasional
    5. umum
    """
    teks = normalisasi_kata_kunci(kata_kunci)
    if _POLA_TRANSAKSIONAL.search(teks):
        return "transaksional"
    if _POLA_LOKAL.search(teks):
        return "lokal"
    if _POLA_PERTIMBANGAN.search(teks):
        return "pertimbangan"
    if _POLA_INFORMASIONAL.search(teks):
        return "informasional"
    return "umum"


def hitung_skor_proksi(
    frekuensi: int,
    maks_frekuensi: int,
    posisi_rata_rata: float,
    intent: str,
) -> float:
    """Menghitung skor proksi prioritas (0.0 - 100.0) dari sinyal Google Suggest.

    CATATAN KEJUJURAN DATA: Skor ini BUKAN volume pencarian bulanan asli,
    melainkan skor proksi prioritas gabungan berbobot dari:
    - Frekuensi kemunculan (skala logaritmik, bobot BOBOT_SKOR_FREKUENSI)
    - Posisi rata-rata di daftar saran (bobot BOBOT_SKOR_POSISI)
    - Bobot kelas intent (bobot BOBOT_SKOR_INTENT)
    """
    if frekuensi <= 0:
        skor_frekuensi = 0.0
    else:
        skala_maks = max(maks_frekuensi, FREKUENSI_REFERENSI_MINIMUM, frekuensi)
        skor_frekuensi = math.log1p(frekuensi) / math.log1p(skala_maks)
        skor_frekuensi = max(0.0, min(1.0, skor_frekuensi))

    posisi_aman = max(1.0, float(posisi_rata_rata))
    skor_posisi = (
        POSISI_SARAN_MAKSIMUM_REFERENSI - posisi_aman + 1.0
    ) / POSISI_SARAN_MAKSIMUM_REFERENSI
    skor_posisi = max(0.0, min(1.0, skor_posisi))

    skor_intent = BOBOT_INTENT.get(intent, BOBOT_INTENT["umum"])

    skor_mentah = 100.0 * (
        BOBOT_SKOR_FREKUENSI * skor_frekuensi
        + BOBOT_SKOR_POSISI * skor_posisi
        + BOBOT_SKOR_INTENT * skor_intent
    )
    return round(max(0.0, min(100.0, skor_mentah)), 1)


def parameter_date_trends(rentang: str) -> str:
    """Memetakan kode rentang CLI (7d/30d/90d/12m/5y) ke parameter `date` Trends."""
    kode = rentang.strip().lower()
    if kode not in PETA_RENTANG_TRENDS:
        daftar = ", ".join(RENTANG_DIDUKUNG)
        raise ValueError(
            f"Rentang waktu '{rentang}' tidak didukung. Pilih salah satu: {daftar}."
        )
    return PETA_RENTANG_TRENDS[kode]


def buat_tautan_trends(
    kata_kunci: Sequence[str],
    negara: str = "DE",
    rentang: str = RENTANG_DEFAULT,
    maks_kata: int = MAKS_KATA_TRENDS,
) -> str:
    """Membuat tautan Google Trends Explore untuk hingga 5 kata kunci teratas.

    Parameter `q` berisi hingga `maks_kata` kata kunci unik dipisah koma ter-encode,
    `geo` sesuai kode negara target, dan `date` sesuai pemetaan `--rentang`.
    Mengembalikan string kosong bila tidak ada kata kunci yang valid.
    """
    kode_negara = negara.strip().upper()
    if kode_negara not in BAHASA_DEFAULT_NEGARA:
        daftar = ", ".join(NEGARA_DIDUKUNG)
        raise ValueError(
            f"Negara '{negara}' tidak didukung. Pilih salah satu: {daftar}."
        )
    param_date = parameter_date_trends(rentang)

    batas = max(1, int(maks_kata))
    daftar_terpilih: list[str] = []
    terlihat: set[str] = set()
    for kata in kata_kunci:
        # Ganti koma internal agar tidak memecah satu kata kunci di parameter `q`.
        bersih = re.sub(r"\s+", " ", str(kata).replace(",", " ").strip())
        kunci = bersih.lower()
        if bersih and kunci not in terlihat:
            terlihat.add(kunci)
            daftar_terpilih.append(bersih)
            if len(daftar_terpilih) >= batas:
                break

    if not daftar_terpilih:
        return ""

    parameter = {
        "geo": kode_negara,
        "date": param_date,
        "q": ",".join(daftar_terpilih),
    }
    query = urllib.parse.urlencode(parameter, quote_via=urllib.parse.quote)
    return f"{ENDPOINT_TRENDS}?{query}"


def buat_pemicu_tahun(tahun_acuan: int | None = None) -> tuple[str, str]:
    """Mengembalikan pasangan tahun berjalan dan tahun berikutnya untuk ekspansi."""
    tahun = tahun_acuan if tahun_acuan is not None else datetime.date.today().year
    return (str(tahun), str(tahun + 1))


def tentukan_halaman_target(intent: str) -> str:
    """Memetakan kelas intent ke jenis halaman target SEO yang direkomendasikan."""
    return HALAMAN_TARGET_INTENT.get(intent, HALAMAN_TARGET_INTENT["umum"])


def hitung_jumlah_kata(kata_kunci: str) -> int:
    """Menghitung jumlah kata dalam kata kunci ternormalisasi."""
    teks = normalisasi_kata_kunci(kata_kunci)
    return len(teks.split()) if teks else 0


def faktor_peluang_long_tail(kata_kunci: str) -> float:
    """Mengembalikan faktor pengali peluang long tail berdasarkan jumlah kata.

    - 3 kata atau lebih: bonus (FAKTOR_LONG_TAIL_PANJANG)
    - 2 kata: netral (FAKTOR_LONG_TAIL_SEDANG)
    - 1 kata: penalti (FAKTOR_LONG_TAIL_PENDEK)
    """
    jumlah_kata = hitung_jumlah_kata(kata_kunci)
    if jumlah_kata >= BATAS_KATA_LONG_TAIL:
        return FAKTOR_LONG_TAIL_PANJANG
    if jumlah_kata <= 1:
        return FAKTOR_LONG_TAIL_PENDEK
    return FAKTOR_LONG_TAIL_SEDANG


def normalisasi_volume_asli(volume_numerik: float, maks_volume: float) -> float:
    """Menormalisasi volume pencarian asli ke skala 0.0 - 100.0 secara logaritmik."""
    if volume_numerik <= 0:
        return 0.0
    skala_maks = max(maks_volume, VOLUME_REFERENSI_MINIMUM, volume_numerik)
    skor = 100.0 * (math.log1p(volume_numerik) / math.log1p(skala_maks))
    return max(0.0, min(100.0, skor))


def hitung_skor_prioritas(
    skor_dasar: float,
    intent: str,
    kata_kunci: str,
) -> float:
    """Menghitung skor prioritas akhir SEO (0.0 - 100.0).

    Rumus:
        (skor_dasar * BOBOT_INTENT[intent] * faktor_peluang_long_tail)
        / FAKTOR_NORMALISASI_PRIORITAS

    Dengan skor_dasar adalah volume asli ternormalisasi (bila tersedia dari
    --impor-kp) atau skor_proksi (bila belum ada volume asli).
    """
    dasar_aman = max(0.0, min(100.0, float(skor_dasar)))
    bobot_intent = BOBOT_INTENT.get(intent, BOBOT_INTENT["umum"])
    faktor_lt = faktor_peluang_long_tail(kata_kunci)
    skor_mentah = (
        dasar_aman * bobot_intent * faktor_lt
    ) / FAKTOR_NORMALISASI_PRIORITAS
    return round(max(0.0, min(100.0, skor_mentah)), 1)


# ============================================================================
# Parser Toleran CSV Ekspor Google Keyword Planner (Inggris, Indonesia, Jerman)
# ============================================================================
_KOLOM_KEYWORD_KP: frozenset[str] = frozenset(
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
_KOLOM_VOLUME_KP: frozenset[str] = frozenset(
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
_KOLOM_CPC_RENDAH_KP: frozenset[str] = frozenset(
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
_KOLOM_CPC_TINGGI_KP: frozenset[str] = frozenset(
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
_PENANDA_NILAI_KOSONG_KP: frozenset[str] = frozenset(
    {"", "-", "--", "---", "—", "–", "n/a", "na", "null", "none"}
)
_POLA_BID_ATAS_KP = re.compile(
    r"(?:top of page bid|bagian atas halaman|halaman atas|"
    r"gebot (?:für|fuer) (?:obere position|seite oben))",
    re.IGNORECASE,
)
_POLA_RENTANG_RENDAH_KP = re.compile(
    r"\b(?:low|rendah|niedrig\w*|unterer?)\b",
    re.IGNORECASE,
)
_POLA_RENTANG_TINGGI_KP = re.compile(
    r"\b(?:high|tinggi|hoch|hoh\w*|oberer)\b",
    re.IGNORECASE,
)


def _normalisasi_nama_kolom(nama: str) -> str:
    """Menyeragamkan nama header kolom CSV agar pencocokan toleran lintas bahasa."""
    bersih = nama.replace("\ufeff", "").strip().lower()
    return re.sub(r"[^\w]+", " ", bersih).strip()


def _identifikasi_peran_kolom(nama_kolom: str) -> str | None:
    """Mengenali peran kolom Keyword Planner (keyword/volume/cpc_rendah/cpc_tinggi)."""
    norm = _normalisasi_nama_kolom(nama_kolom)
    if not norm:
        return None
    if norm in _KOLOM_KEYWORD_KP:
        return "keyword"
    if norm in _KOLOM_VOLUME_KP:
        return "volume"
    if norm in _KOLOM_CPC_RENDAH_KP:
        return "cpc_rendah"
    if norm in _KOLOM_CPC_TINGGI_KP:
        return "cpc_tinggi"

    if (
        "monthly search" in norm
        or "penelusuran bulanan" in norm
        or "pencarian bulanan" in norm
        or ("suchanfragen" in norm and ("monat" in norm or "durchschn" in norm))
    ):
        return "volume"

    if _POLA_BID_ATAS_KP.search(norm):
        if _POLA_RENTANG_RENDAH_KP.search(norm):
            return "cpc_rendah"
        if _POLA_RENTANG_TINGGI_KP.search(norm):
            return "cpc_tinggi"

    return None


def _nilai_kosong_kp(teks: str) -> bool:
    """True bila sel CSV Keyword Planner kosong atau berisi placeholder tanda hubung."""
    bersih = teks.replace("\ufeff", "").replace("\xa0", " ").strip().lower()
    return bersih in _PENANDA_NILAI_KOSONG_KP


def _parse_angka_desimal_fleksibel(teks_angka: str, selalu_ribuan_tiga_digit: bool = True) -> float | None:
    """Mengurai string angka bertanda ribuan/desimal gaya EN, DE, maupun ID."""
    s = re.sub(r"\s+", "", teks_angka.strip())
    if not s:
        return None

    ada_titik = "." in s
    ada_koma = "," in s

    if ada_titik and ada_koma:
        # Pemisah yang muncul paling kanan adalah pemisah desimal.
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif ada_koma:
        if s.count(",") > 1:
            s = s.replace(",", "")
        else:
            kiri, kanan = s.split(",")
            if selalu_ribuan_tiga_digit and len(kanan) == 3 and kiri and kiri != "0":
                s = kiri + kanan
            else:
                s = f"{kiri}.{kanan}"
    elif ada_titik:
        if s.count(".") > 1:
            s = s.replace(".", "")
        else:
            kiri, kanan = s.split(".")
            if selalu_ribuan_tiga_digit and len(kanan) == 3 and kiri and kiri != "0":
                s = kiri + kanan
            else:
                s = f"{kiri}.{kanan}"

    try:
        return float(s)
    except ValueError:
        return None


def _urai_satuan_volume(token: str) -> float | None:
    """Mengurai satu nilai volume pencarian (termasuk satuan K/M/Tsd./rb/jt)."""
    bersih = token.replace("\xa0", " ").strip()
    cocok = re.fullmatch(
        r"([0-9][0-9.,\s]*)\s*(k|tsd\.?|rb|ribu|m|mio\.?|jt|juta)?",
        bersih,
        re.IGNORECASE,
    )
    if not cocok:
        return None

    bagian_angka = cocok.group(1).strip()
    sufiks = (cocok.group(2) or "").lower().rstrip(".")

    if sufiks in ("k", "tsd", "rb", "ribu"):
        pengali = 1_000.0
    elif sufiks in ("m", "mio", "jt", "juta"):
        pengali = 1_000_000.0
    else:
        pengali = 1.0

    # Bila ada sufiks (mis. 1,5K atau 1.5K), titik/koma hampir selalu desimal.
    nilai = _parse_angka_desimal_fleksibel(
        bagian_angka,
        selalu_ribuan_tiga_digit=(pengali == 1.0),
    )
    if nilai is None or nilai < 0:
        return None
    return nilai * pengali


def urai_volume_kp(nilai_mentah: str) -> tuple[str, float | None]:
    """Mengurai sel volume Keyword Planner menjadi (teks_csv_jujur, nilai_numerik).

    - Angka tunggal (mis. '12,100', '12.100', '1.5K') -> ('12100', 12100.0).
    - Rentang akun non-iklan (mis. '1K – 10K', '1.000 - 10.000') -> mempertahankan
      format rentang bersih untuk kolom `volume_asli` (tanpa mengarang angka pasti)
      dan menghitung titik tengah logaritmik (geometrik) khusus untuk normalisasi
      `skor_prioritas`.
    - Kosong / '-' / tidak valid -> ('', None).
    """
    if _nilai_kosong_kp(nilai_mentah):
        return "", None

    bersih = re.sub(r"\s+", " ", nilai_mentah.replace("\xa0", " ").strip())

    bagian_rentang = re.split(
        r"\s*(?:[–—-]|(?:\b(?:to|bis|sampai)\b))\s*",
        bersih,
        maxsplit=1,
        flags=re.IGNORECASE,
    )
    if len(bagian_rentang) == 2 and bagian_rentang[0] and bagian_rentang[1]:
        bawah = _urai_satuan_volume(bagian_rentang[0])
        atas = _urai_satuan_volume(bagian_rentang[1])
        if bawah is not None and atas is not None:
            teks_rentang = f"{bagian_rentang[0].strip()} - {bagian_rentang[1].strip()}"
            if bawah > 0 and atas > 0:
                numerik = math.sqrt(bawah * atas)
            else:
                numerik = (bawah + atas) / 2.0
            return teks_rentang, numerik

    nilai_tunggal = _urai_satuan_volume(bersih)
    if nilai_tunggal is None:
        return "", None

    bulat = round(nilai_tunggal)
    return str(bulat), float(bulat)


def urai_cpc_kp(nilai_mentah: str) -> str:
    """Mengurai sel CPC (Top of page bid) menjadi angka 2 desimal atau string kosong.

    Mendukung simbol mata uang (€, $, £, Rp, EUR, USD, CHF, IDR) serta format
    desimal koma (DE/ID) maupun titik (EN). Tidak pernah mengarang nilai CPC.
    """
    if _nilai_kosong_kp(nilai_mentah):
        return ""

    bersih = nilai_mentah.replace("\xa0", " ").strip()
    cocok = re.search(r"-?\d[\d.,\s]*\d|-?\d", bersih)
    if not cocok:
        return ""

    token = cocok.group(0).strip()
    if token.startswith("-"):
        return ""

    nilai = _parse_angka_desimal_fleksibel(token, selalu_ribuan_tiga_digit=True)
    if nilai is None or nilai < 0:
        return ""
    return f"{nilai:.2f}"


def deteksi_header_csv_kp(
    daftar_baris: Sequence[str],
    maks_baris_pindai: int = 50,
) -> tuple[int, str, dict[str, int]]:
    """Mendeteksi baris header, pemisah (, ; tab), dan posisi kolom Keyword Planner.

    Otomatis melewati baris judul/metadata di atas header (misalnya judul ekspor
    dan rentang tanggal bawaan Google Keyword Planner).

    Raises:
        ValueError: Jika header dengan kolom kata kunci tidak ditemukan.
    """
    terbaik: tuple[tuple[int, int, int], int, str, dict[str, int]] | None = None
    baris_non_kosong_dipindai = 0

    for indeks, baris in enumerate(daftar_baris):
        if not baris.strip():
            continue
        baris_non_kosong_dipindai += 1
        if baris_non_kosong_dipindai > maks_baris_pindai:
            break

        for urutan_pemisah, pemisah in enumerate(PEMISAH_CSV_KP_KANDIDAT):
            try:
                sel = next(csv.reader([baris], delimiter=pemisah))
            except csv.Error:
                continue
            if len(sel) < 2:
                continue

            peta: dict[str, int] = {}
            for idx_kolom, nama_kolom in enumerate(sel):
                peran = _identifikasi_peran_kolom(nama_kolom)
                if peran is not None and peran not in peta:
                    peta[peran] = idx_kolom

            if "keyword" not in peta:
                continue

            # Prioritaskan kecocokan terbanyak (keyword + volume + cpc rendah/tinggi),
            # lalu baris paling atas, lalu urutan pemisah kandidat.
            kunci_peringkat = (len(peta), -indeks, -urutan_pemisah)
            if terbaik is None or kunci_peringkat > terbaik[0]:
                terbaik = (kunci_peringkat, indeks, pemisah, peta)

    if terbaik is None:
        raise ValueError(
            "Header CSV Google Keyword Planner tidak dikenali. Pastikan file "
            "memiliki kolom kata kunci (Keyword / Kata kunci / Suchbegriff) "
            "dengan pemisah koma (,), titik koma (;), atau tab."
        )

    _, indeks_header, pemisah_terpilih, peta_kolom = terbaik
    return indeks_header, pemisah_terpilih, peta_kolom


def urai_csv_keyword_planner(isi_teks: str) -> dict[str, DataKeywordPlanner]:
    """Mengurai teks CSV ekspor Google Keyword Planner menjadi peta ternormalisasi."""
    daftar_baris = isi_teks.splitlines()
    if not daftar_baris:
        raise ValueError("File CSV Google Keyword Planner kosong.")

    indeks_header, pemisah, peta_kolom = deteksi_header_csv_kp(daftar_baris)
    sisa_teks = "\n".join(daftar_baris[indeks_header + 1 :])

    hasil: dict[str, DataKeywordPlanner] = {}
    if not sisa_teks.strip():
        return hasil

    idx_kw = peta_kolom["keyword"]
    idx_vol = peta_kolom.get("volume")
    idx_cpc_r = peta_kolom.get("cpc_rendah")
    idx_cpc_t = peta_kolom.get("cpc_tinggi")

    pembaca = csv.reader(io.StringIO(sisa_teks), delimiter=pemisah)
    for baris in pembaca:
        if not baris or idx_kw >= len(baris):
            continue
        kunci = normalisasi_kata_kunci(baris[idx_kw])
        if not kunci:
            continue

        vol_teks, vol_num = (
            urai_volume_kp(baris[idx_vol])
            if idx_vol is not None and idx_vol < len(baris)
            else ("", None)
        )
        cpc_r = (
            urai_cpc_kp(baris[idx_cpc_r])
            if idx_cpc_r is not None and idx_cpc_r < len(baris)
            else ""
        )
        cpc_t = (
            urai_cpc_kp(baris[idx_cpc_t])
            if idx_cpc_t is not None and idx_cpc_t < len(baris)
            else ""
        )

        lama = hasil.get(kunci)
        if lama is not None:
            # Pertahankan nilai terisi jika ada baris duplikat untuk kata kunci sama.
            if not vol_teks and lama.volume_asli:
                vol_teks = lama.volume_asli
                vol_num = lama.volume_numerik
            if not cpc_r and lama.cpc_rendah:
                cpc_r = lama.cpc_rendah
            if not cpc_t and lama.cpc_tinggi:
                cpc_t = lama.cpc_tinggi

        hasil[kunci] = DataKeywordPlanner(
            kata_kunci=kunci,
            volume_asli=vol_teks,
            volume_numerik=vol_num,
            cpc_rendah=cpc_r,
            cpc_tinggi=cpc_t,
        )

    return hasil


def _dekode_bytes_csv_kp(konten_mentah: bytes) -> str:
    """Mendekode bytes file CSV Keyword Planner (UTF-16/UTF-8 BOM/UTF-8/CP1252)."""
    if konten_mentah.startswith((b"\xff\xfe", b"\xfe\xff")):
        return konten_mentah.decode("utf-16")
    if konten_mentah.startswith(b"\xef\xbb\xbf"):
        return konten_mentah.decode("utf-8-sig")
    if b"\x00" in konten_mentah[:200]:
        try:
            return konten_mentah.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return konten_mentah.decode(encoding)
        except UnicodeDecodeError:
            continue
    return konten_mentah.decode("latin-1", errors="replace")


def muat_file_keyword_planner(jalur_file: str | Path) -> dict[str, DataKeywordPlanner]:
    """Membaca dan mengurai file CSV ekspor Google Keyword Planner dari disk."""
    jalur = Path(jalur_file)
    konten_mentah = jalur.read_bytes()
    teks = _dekode_bytes_csv_kp(konten_mentah)
    return urai_csv_keyword_planner(teks)


def gabungkan_data_keyword_planner(
    hasil: Sequence[HasilKataKunci],
    data_kp: Mapping[str, DataKeywordPlanner] | None = None,
) -> list[HasilKataKunci]:
    """Menggabungkan data asli Google Keyword Planner dan menghitung skor prioritas.

    Penggabungan dilakukan berdasarkan kata kunci ternormalisasi. Bila data volume
    asli tersedia untuk suatu kata kunci, skor dasar memakai volume asli
    ternormalisasi; bila tidak, memakai skor_proksi. Tidak pernah mengarang CPC.
    """
    if not hasil:
        return []

    peta_kp_norm: dict[str, DataKeywordPlanner] = {}
    if data_kp:
        for kunci_mentah, entri in data_kp.items():
            kunci_norm = normalisasi_kata_kunci(kunci_mentah)
            if kunci_norm:
                peta_kp_norm[kunci_norm] = entri

    # Cari volume asli maksimum di antara kata kunci yang cocok dalam sesi ini.
    daftar_volume_valid: list[float] = []
    for item in hasil:
        kunci = normalisasi_kata_kunci(item.kata_kunci)
        entri_kp = peta_kp_norm.get(kunci)
        if (
            entri_kp is not None
            and entri_kp.ada_data
            and entri_kp.volume_numerik is not None
        ):
            daftar_volume_valid.append(entri_kp.volume_numerik)
    maks_volume_asli = max(daftar_volume_valid, default=0.0)

    hasil_gabungan: list[HasilKataKunci] = []
    for item in hasil:
        kunci = normalisasi_kata_kunci(item.kata_kunci)
        entri_kp = peta_kp_norm.get(kunci)
        if entri_kp is not None and entri_kp.ada_data:
            volume_asli = entri_kp.volume_asli
            cpc_rendah = entri_kp.cpc_rendah
            cpc_tinggi = entri_kp.cpc_tinggi
            sumber_data = SUMBER_DATA_KP
            volume_numerik = entri_kp.volume_numerik
        else:
            volume_asli = ""
            cpc_rendah = ""
            cpc_tinggi = ""
            sumber_data = SUMBER_DATA_PROKSI
            volume_numerik = None

        if volume_numerik is not None:
            skor_dasar = normalisasi_volume_asli(volume_numerik, maks_volume_asli)
        else:
            skor_dasar = item.skor_proksi

        halaman_target = tentukan_halaman_target(item.intent)
        skor_prioritas = hitung_skor_prioritas(
            skor_dasar=skor_dasar,
            intent=item.intent,
            kata_kunci=item.kata_kunci,
        )
        hasil_gabungan.append(
            HasilKataKunci(
                kata_kunci=item.kata_kunci,
                intent=item.intent,
                halaman_target=halaman_target,
                skor_prioritas=skor_prioritas,
                skor_proksi=item.skor_proksi,
                frekuensi=item.frekuensi,
                posisi_rata_rata=item.posisi_rata_rata,
                kata_benih=item.kata_benih,
                volume_asli=volume_asli,
                cpc_rendah=cpc_rendah,
                cpc_tinggi=cpc_tinggi,
                sumber_data=sumber_data,
            )
        )

    hasil_gabungan.sort(
        key=lambda item: (
            -item.skor_prioritas,
            -item.skor_proksi,
            -item.frekuensi,
            item.posisi_rata_rata,
            item.kata_kunci,
        )
    )
    return hasil_gabungan


def agregasi_kata_kunci(
    daftar_observasi: Iterable[ObservasiSaran],
    data_kp: Mapping[str, DataKeywordPlanner] | None = None,
) -> list[HasilKataKunci]:
    """Melakukan deduplikasi, menghitung metrik, gabung data KP, dan mengurutkan.

    Args:
        daftar_observasi: Kumpulan observasi saran (kata kunci, benih asal, posisi).
        data_kp: Opsional peta data asli hasil impor CSV Google Keyword Planner.

    Returns:
        Daftar HasilKataKunci unik diurutkan berdasarkan skor_prioritas menurun,
        skor_proksi menurun, frekuensi menurun, posisi rata-rata menaik, dan alfabetis.
    """
    akumulasi: dict[str, dict[str, object]] = {}

    for obs in daftar_observasi:
        if not isinstance(obs.kata_kunci, str):
            continue
        bersih = normalisasi_kata_kunci(obs.kata_kunci)
        if not bersih:
            continue

        posisi_valid = max(1, int(obs.posisi))
        benih_bersih = re.sub(r"\s+", " ", str(obs.kata_benih).strip())

        entri = akumulasi.get(bersih)
        if entri is None:
            entri = {
                "frekuensi": 0,
                "jumlah_posisi": 0,
                "benih_list": [],
                "benih_terlihat": set(),
            }
            akumulasi[bersih] = entri

        entri["frekuensi"] = int(entri["frekuensi"]) + 1
        entri["jumlah_posisi"] = int(entri["jumlah_posisi"]) + posisi_valid

        if benih_bersih:
            benih_kunci = benih_bersih.lower()
            terlihat: set[str] = entri["benih_terlihat"]  # type: ignore[assignment]
            if benih_kunci not in terlihat:
                terlihat.add(benih_kunci)
                daftar_benih: list[str] = entri["benih_list"]  # type: ignore[assignment]
                daftar_benih.append(benih_bersih)

    if not akumulasi:
        return []

    maks_frekuensi = max(int(item["frekuensi"]) for item in akumulasi.values())

    hasil_awal: list[HasilKataKunci] = []
    for kata_kunci, entri in akumulasi.items():
        frekuensi = int(entri["frekuensi"])
        jumlah_posisi = int(entri["jumlah_posisi"])
        posisi_rata_rata = round(jumlah_posisi / frekuensi, 2)
        intent = klasifikasi_intent(kata_kunci)
        halaman_target = tentukan_halaman_target(intent)
        skor_proksi = hitung_skor_proksi(
            frekuensi=frekuensi,
            maks_frekuensi=maks_frekuensi,
            posisi_rata_rata=posisi_rata_rata,
            intent=intent,
        )
        benih_asal: list[str] = entri["benih_list"]  # type: ignore[assignment]
        hasil_awal.append(
            HasilKataKunci(
                kata_kunci=kata_kunci,
                intent=intent,
                halaman_target=halaman_target,
                skor_prioritas=0.0,
                skor_proksi=skor_proksi,
                frekuensi=frekuensi,
                posisi_rata_rata=posisi_rata_rata,
                kata_benih=tuple(benih_asal),
            )
        )

    return gabungkan_data_keyword_planner(hasil_awal, data_kp=data_kp)


def urai_kata_benih(argumen_benih: Sequence[str]) -> list[str]:
    """Memecah input kata benih yang dipisahkan koma menjadi daftar unik bersih."""
    gabungan = " ".join(argumen_benih)
    hasil: list[str] = []
    terlihat: set[str] = set()
    for bagian in gabungan.split(","):
        benih = re.sub(r"\s+", " ", bagian.strip())
        kunci = benih.lower()
        if benih and kunci not in terlihat:
            terlihat.add(kunci)
            hasil.append(benih)
    return hasil


def bangun_daftar_kueri(
    kata_benih: Sequence[str],
    bahasa: str = "de",
    tanpa_alfabet: bool = False,
    tahun_acuan: int | None = None,
) -> list[KueriRiset]:
    """Menyusun daftar kueri ekspansi dari kata benih beserta benih asalnya.

    - Selalu menyertakan kata benih asli.
    - Menambahkan ekspansi huruf a-z bila tanpa_alfabet=False.
    - Menambahkan kata pemicu intent khusus bahasa Jerman ('de') atau
      Inggris ('en').
    - Menambahkan pemicu tahun berjalan dan tahun berikutnya untuk semua bahasa,
      plus frasa musim Jerman ('im winter', 'im sommer') bila bahasa 'de'.
    """
    kueri_list: list[KueriRiset] = []
    terlihat: set[str] = set()

    def tambah(teks: str, benih_asal: str) -> None:
        bersih = re.sub(r"\s+", " ", teks.strip())
        kunci = bersih.lower()
        if bersih and kunci not in terlihat:
            terlihat.add(kunci)
            kueri_list.append(KueriRiset(kueri=bersih, kata_benih=benih_asal))

    bahasa_utama = kode_bahasa_utama(bahasa)
    if bahasa_utama == "de":
        prefiks_pemicu = PEMICU_PREFIKS_DE
        sufiks_pemicu = PEMICU_SUFIKS_DE
        musim_pemicu = PEMICU_MUSIM_DE
    elif bahasa_utama == "en":
        prefiks_pemicu = PEMICU_PREFIKS_EN
        sufiks_pemicu = PEMICU_SUFIKS_EN
        musim_pemicu = ()
    else:
        prefiks_pemicu = ()
        sufiks_pemicu = ()
        musim_pemicu = ()

    pemicu_tahun = buat_pemicu_tahun(tahun_acuan)

    for benih in kata_benih:
        benih_bersih = re.sub(r"\s+", " ", benih.strip())
        if not benih_bersih:
            continue
        token_benih = set(benih_bersih.lower().split())
        tambah(benih_bersih, benih_bersih)
        if not tanpa_alfabet:
            for huruf in string.ascii_lowercase:
                tambah(f"{benih_bersih} {huruf}", benih_bersih)
        for prefiks in prefiks_pemicu:
            tambah(f"{prefiks} {benih_bersih}", benih_bersih)
        for sufiks in sufiks_pemicu:
            tambah(f"{benih_bersih} {sufiks}", benih_bersih)
        for tahun_str in pemicu_tahun:
            if tahun_str not in token_benih:
                tambah(f"{benih_bersih} {tahun_str}", benih_bersih)
        for frasa_musim in musim_pemicu:
            tambah(f"{benih_bersih} {frasa_musim}", benih_bersih)

    return kueri_list


def urai_respons_suggest(isi_teks: str) -> list[str]:
    """Mengurai respons JSON Google Suggest (client=firefox)."""
    try:
        data = json.loads(isi_teks)
    except json.JSONDecodeError as galat:
        raise ValueError(f"Respons JSON tidak valid: {galat}") from galat

    if not isinstance(data, list) or len(data) < 2 or not isinstance(data[1], list):
        raise ValueError("Struktur respons Google Suggest tidak sesuai format firefox.")

    return [item for item in data[1] if isinstance(item, str) and item.strip()]


def ambil_saran_google(
    kueri: str,
    negara: str,
    bahasa: str,
    timeout: float = TIMEOUT_REQUEST_DETIK,
) -> tuple[list[str], str | None]:
    """Mengambil saran autocomplete dari Google Suggest untuk satu kueri.

    Menangani galat HTTP, jaringan, timeout, atau format respons tanpa crash.
    """
    parameter = {
        "client": "firefox",
        "q": kueri,
        "hl": bahasa.lower(),
        "gl": negara.lower(),
        "ie": "utf-8",
        "oe": "utf-8",
    }
    url = f"{ENDPOINT_SUGGEST}?{urllib.parse.urlencode(parameter)}"
    header = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": f"{bahasa.lower()}-{negara.upper()},{bahasa.lower()};q=0.9",
    }
    permintaan = urllib.request.Request(url, headers=header)

    try:
        with urllib.request.urlopen(permintaan, timeout=timeout) as respons:
            konten_mentah = respons.read()
            charset = respons.headers.get_content_charset() or "utf-8"
        try:
            teks = konten_mentah.decode(charset)
        except (LookupError, UnicodeDecodeError):
            teks = konten_mentah.decode("latin-1", errors="replace")
        return urai_respons_suggest(teks), None
    except urllib.error.HTTPError as galat:
        return [], f"HTTP {galat.code}: {galat.reason}"
    except urllib.error.URLError as galat:
        return [], f"Galat jaringan: {galat.reason}"
    except (http.client.HTTPException, TimeoutError, OSError, ValueError) as galat:
        return [], str(galat)


def kumpulkan_saran(
    daftar_kueri: Sequence[KueriRiset],
    negara: str,
    bahasa: str,
    jeda_detik: float = JEDA_REQUEST_DETIK,
    timeout: float = TIMEOUT_REQUEST_DETIK,
) -> tuple[list[ObservasiSaran], StatistikRequest]:
    """Mengambil saran untuk seluruh kueri dengan jeda sopan dan penanganan Ctrl+C."""
    semua_observasi: list[ObservasiSaran] = []
    berhasil = 0
    gagal = 0
    terhenti_pengguna = False
    total = len(daftar_kueri)
    tty_stderr = sys.stderr.isatty()
    ada_baris_progres = False

    def bersihkan_progres() -> None:
        nonlocal ada_baris_progres
        if tty_stderr and ada_baris_progres:
            print("\r" + " " * 78 + "\r", end="", file=sys.stderr, flush=True)
            ada_baris_progres = False

    try:
        for indeks, item_kueri in enumerate(daftar_kueri, start=1):
            if tty_stderr:
                print(
                    f"\r[Progres] {indeks}/{total} kueri "
                    f"(berhasil: {berhasil}, gagal: {gagal})...",
                    end="",
                    file=sys.stderr,
                    flush=True,
                )
                ada_baris_progres = True

            saran, galat = ambil_saran_google(
                item_kueri.kueri,
                negara=negara,
                bahasa=bahasa,
                timeout=timeout,
            )
            if galat is not None:
                gagal += 1
                bersihkan_progres()
                print(
                    f"[Peringatan] ({indeks}/{total}) Gagal untuk '{item_kueri.kueri}': {galat}",
                    file=sys.stderr,
                )
            else:
                berhasil += 1
                for posisi, teks_saran in enumerate(saran, start=1):
                    semua_observasi.append(
                        ObservasiSaran(
                            kata_kunci=teks_saran,
                            kata_benih=item_kueri.kata_benih,
                            posisi=posisi,
                        )
                    )

            if indeks < total and jeda_detik > 0:
                time.sleep(jeda_detik)
    except KeyboardInterrupt:
        terhenti_pengguna = True
        bersihkan_progres()
        print(
            "\n[Info] Proses dihentikan oleh pengguna (Ctrl+C). "
            "Menampilkan hasil parsial yang sudah terkumpul...",
            file=sys.stderr,
        )
    finally:
        bersihkan_progres()

    statistik = StatistikRequest(
        total_direncanakan=total,
        total_diproses=berhasil + gagal,
        berhasil=berhasil,
        gagal=gagal,
        total_saran_mentah=len(semua_observasi),
        terhenti_pengguna=terhenti_pengguna,
    )
    return semua_observasi, statistik


def _ringkas_cpc(item: HasilKataKunci) -> str:
    """Memformat rentang CPC ringkas untuk tampilan terminal tanpa mengarang angka."""
    if item.cpc_rendah and item.cpc_tinggi:
        return f"{item.cpc_rendah}-{item.cpc_tinggi}"
    if item.cpc_rendah:
        return item.cpc_rendah
    if item.cpc_tinggi:
        return item.cpc_tinggi
    return "-"


def format_tabel(
    hasil: Sequence[HasilKataKunci],
    maks_baris: int = MAKS_BARIS_TABEL_DEFAULT,
) -> str:
    """Memformat hasil kata kunci menjadi tabel terminal berurutan skor prioritas menurun.

    Tanpa data Keyword Planner:
        Skor Prioritas | Skor Proksi | Intent | Kata Kunci | Frekuensi
    Dengan data Keyword Planner:
        Skor Prioritas | Skor Proksi | Vol Asli | CPC | Intent | Kata Kunci | Frekuensi
    """
    if not hasil:
        return "Tidak ada saran kata kunci yang ditemukan."

    batas = max(1, maks_baris)
    tampil = hasil[:batas]
    ada_data_kp = any(item.sumber_data == SUMBER_DATA_KP for item in hasil)

    prio_teks = [f"{item.skor_prioritas:.1f}" for item in tampil]
    proksi_teks = [f"{item.skor_proksi:.1f}" for item in tampil]
    frek_teks = [str(item.frekuensi) for item in tampil]

    if ada_data_kp:
        vol_teks = [item.volume_asli or "-" for item in tampil]
        cpc_teks = [_ringkas_cpc(item) for item in tampil]
        judul_kolom = (
            "Skor Prioritas",
            "Skor Proksi",
            "Vol Asli",
            "CPC",
            "Intent",
            "Kata Kunci",
            "Frekuensi",
        )
        lebar_prio = max(len(judul_kolom[0]), *(len(s) for s in prio_teks))
        lebar_proksi = max(len(judul_kolom[1]), *(len(s) for s in proksi_teks))
        lebar_vol = max(len(judul_kolom[2]), *(len(s) for s in vol_teks))
        lebar_cpc = max(len(judul_kolom[3]), *(len(s) for s in cpc_teks))
        lebar_intent = max(len(judul_kolom[4]), *(len(item.intent) for item in tampil))
        lebar_kata = max(
            len(judul_kolom[5]), *(len(item.kata_kunci) for item in tampil)
        )
        lebar_frek = max(len(judul_kolom[6]), *(len(f) for f in frek_teks))

        garis = (
            f"+-{'-' * lebar_prio}-+-{'-' * lebar_proksi}-+-{'-' * lebar_vol}-+"
            f"-{'-' * lebar_cpc}-+-{'-' * lebar_intent}-+-{'-' * lebar_kata}-+"
            f"-{'-' * lebar_frek}-+"
        )
        baris = [
            garis,
            (
                f"| {judul_kolom[0]:>{lebar_prio}} "
                f"| {judul_kolom[1]:>{lebar_proksi}} "
                f"| {judul_kolom[2]:>{lebar_vol}} "
                f"| {judul_kolom[3]:>{lebar_cpc}} "
                f"| {judul_kolom[4]:<{lebar_intent}} "
                f"| {judul_kolom[5]:<{lebar_kata}} "
                f"| {judul_kolom[6]:>{lebar_frek}} |"
            ),
            garis,
        ]
        for item, p_t, s_t, v_t, c_t, f_t in zip(
            tampil, prio_teks, proksi_teks, vol_teks, cpc_teks, frek_teks
        ):
            baris.append(
                f"| {p_t:>{lebar_prio}} "
                f"| {s_t:>{lebar_proksi}} "
                f"| {v_t:>{lebar_vol}} "
                f"| {c_t:>{lebar_cpc}} "
                f"| {item.intent:<{lebar_intent}} "
                f"| {item.kata_kunci:<{lebar_kata}} "
                f"| {f_t:>{lebar_frek}} |"
            )
        baris.append(garis)
    else:
        judul_kolom = (
            "Skor Prioritas",
            "Skor Proksi",
            "Intent",
            "Kata Kunci",
            "Frekuensi",
        )
        lebar_prio = max(len(judul_kolom[0]), *(len(s) for s in prio_teks))
        lebar_proksi = max(len(judul_kolom[1]), *(len(s) for s in proksi_teks))
        lebar_intent = max(len(judul_kolom[2]), *(len(item.intent) for item in tampil))
        lebar_kata = max(
            len(judul_kolom[3]), *(len(item.kata_kunci) for item in tampil)
        )
        lebar_frek = max(len(judul_kolom[4]), *(len(f) for f in frek_teks))

        garis = (
            f"+-{'-' * lebar_prio}-+-{'-' * lebar_proksi}-+-{'-' * lebar_intent}-+"
            f"-{'-' * lebar_kata}-+-{'-' * lebar_frek}-+"
        )
        baris = [
            garis,
            (
                f"| {judul_kolom[0]:>{lebar_prio}} "
                f"| {judul_kolom[1]:>{lebar_proksi}} "
                f"| {judul_kolom[2]:<{lebar_intent}} "
                f"| {judul_kolom[3]:<{lebar_kata}} "
                f"| {judul_kolom[4]:>{lebar_frek}} |"
            ),
            garis,
        ]
        for item, p_t, s_t, f_t in zip(tampil, prio_teks, proksi_teks, frek_teks):
            baris.append(
                f"| {p_t:>{lebar_prio}} "
                f"| {s_t:>{lebar_proksi}} "
                f"| {item.intent:<{lebar_intent}} "
                f"| {item.kata_kunci:<{lebar_kata}} "
                f"| {f_t:>{lebar_frek}} |"
            )
        baris.append(garis)

    if len(hasil) > len(tampil):
        baris.append(
            f"Menampilkan {len(tampil)} dari {len(hasil)} kata kunci unik teratas "
            f"(dibatasi --maks {batas}; ekspor --out CSV menyimpan seluruh hasil unik)."
        )

    baris.append(
        "Catatan: 'Skor Prioritas' (0-100) menggabungkan skor dasar (volume asli "
        "ternormalisasi bila ada, atau Skor Proksi), bobot intent, dan faktor peluang "
        "long tail. 'Skor Proksi' (0-100) berbasis sinyal Google Suggest, BUKAN volume "
        "pencarian bulanan asli."
    )
    return "\n".join(baris)


def format_ringkasan(
    hasil: Sequence[HasilKataKunci],
    statistik: StatistikRequest | None = None,
    negara: str | None = None,
    bahasa: str | None = None,
    rentang: str = RENTANG_DEFAULT,
    tautan_trends: str | None = None,
    file_impor_kp: str | None = None,
    total_baris_kp: int | None = None,
) -> str:
    """Menyusun ringkasan total unik, data KP, tautan Trends, intent, dan rekomendasi SEO."""
    total_unik = len(hasil)
    penghitung_intent: Counter[str] = Counter(item.intent for item in hasil)
    jumlah_data_asli = sum(1 for item in hasil if item.sumber_data == SUMBER_DATA_KP)
    persen_data_asli = (jumlah_data_asli / total_unik * 100.0) if total_unik > 0 else 0.0

    param_date = parameter_date_trends(rentang)
    tautan_aktif = tautan_trends
    if tautan_aktif is None and hasil and negara:
        tautan_aktif = buat_tautan_trends(
            [item.kata_kunci for item in hasil[:MAKS_KATA_TRENDS]],
            negara=negara,
            rentang=rentang,
        )

    baris: list[str] = [
        "=== RINGKASAN RISET KATA KUNCI & PRIORITAS SEO ===",
    ]
    if negara and bahasa:
        baris.append(f"Target negara / bahasa : {negara} / {bahasa}")
    baris.append(f"Rentang waktu Trends   : {rentang} (parameter date='{param_date}')")
    baris.append(f"Total kata kunci unik  : {total_unik}")
    if file_impor_kp:
        info_file = f"file: {file_impor_kp}"
        if total_baris_kp is not None:
            info_file += f", {total_baris_kp} entri unik terbaca"
        baris.append(
            f"Terisi data asli KP    : {jumlah_data_asli} dari {total_unik} kata kunci "
            f"({persen_data_asli:.1f}%) [{info_file}]"
        )
    elif jumlah_data_asli > 0:
        baris.append(
            f"Terisi data asli KP    : {jumlah_data_asli} dari {total_unik} kata kunci "
            f"({persen_data_asli:.1f}%)"
        )
    else:
        baris.append(
            f"Terisi data asli KP    : 0 dari {total_unik} kata kunci "
            "(tanpa --impor-kp; semua memakai proksi, tanpa CPC tebakan)"
        )

    baris.append("")
    baris.append(
        f"Tautan Google Trends (maks {MAKS_KATA_TRENDS} kata kunci skor prioritas teratas):"
    )
    if tautan_aktif:
        baris.append(f"  {tautan_aktif}")
        baris.append(
            "  Catatan: Autocomplete tidak memiliki data waktu; baca tren naik/turun "
            "dan pola musiman secara manual pada grafik Google Trends di atas."
        )
    else:
        baris.append("  (Tautan tidak tersedia karena belum ada kata kunci hasil riset.)")

    baris.append("")
    baris.append("Jumlah kata kunci per intent:")
    for kelas in URUTAN_INTENT:
        jumlah = penghitung_intent.get(kelas, 0)
        persen = (jumlah / total_unik * 100.0) if total_unik > 0 else 0.0
        target = tentukan_halaman_target(kelas)
        baris.append(
            f"  - {kelas:<14}: {jumlah:>4} ({persen:5.1f}%) -> {target}"
        )

    def tambah_daftar_teratas(judul: str, target_intent: str, batas: int = 10) -> None:
        baris.append("")
        baris.append(f"{judul}:")
        terpilih = [item for item in hasil if item.intent == target_intent][:batas]
        if not terpilih:
            baris.append(f"  (Tidak ditemukan kata kunci kelas '{target_intent}')")
            return
        for nomor, item in enumerate(terpilih, start=1):
            detail = [
                f"prioritas: {item.skor_prioritas:.1f}",
                f"proksi: {item.skor_proksi:.1f}",
                f"frek: {item.frekuensi}",
                f"pos rata-rata: {item.posisi_rata_rata:.2f}",
            ]
            if item.sumber_data == SUMBER_DATA_KP:
                if item.volume_asli:
                    detail.append(f"vol asli: {item.volume_asli}")
                cpc_ringkas = _ringkas_cpc(item)
                if cpc_ringkas != "-":
                    detail.append(f"cpc: {cpc_ringkas}")
            baris.append(f"  {nomor:>2}. {item.kata_kunci} [{' | '.join(detail)}]")

    tambah_daftar_teratas(
        "10 Teratas Transaksional (berdasarkan Skor Prioritas)",
        "transaksional",
    )
    tambah_daftar_teratas(
        "10 Teratas Pertimbangan (berdasarkan Skor Prioritas)",
        "pertimbangan",
    )

    baris.append("")
    baris.append("Rekomendasi SEO & Peta Halaman Target:")
    for kelas in URUTAN_INTENT:
        jumlah = penghitung_intent.get(kelas, 0)
        target = tentukan_halaman_target(kelas)
        contoh = [item.kata_kunci for item in hasil if item.intent == kelas][:2]
        contoh_teks = f" | contoh: {', '.join(contoh)}" if contoh else ""
        baris.append(
            f"  - {kelas:<14} -> {target:<27} ({jumlah} kata kunci{contoh_teks})"
        )
    baris.extend(
        [
            "  * Anti kanibalisasi (Satu Intent Satu Halaman): Petakan setiap kelompok",
            "    intent ke satu halaman utama yang sesuai. Jangan membuat dua halaman",
            "    berbeda untuk intent & topik yang sama, dan pisahkan halaman jualan",
            "    (transaksional) dari artikel panduan (informasional) agar tidak saling",
            "    bersaing di hasil pencarian Google.",
            "  * Bukti pengalaman asli: Perkuat halaman dengan bukti penggunaan nyata",
            "    (foto/video uji langsung, data pengukuran sendiri, kelebihan-kekurangan",
            "    jujur, serta informasi harga/garansi/pengiriman lokal pasar target) agar",
            "    unggul dibanding konten generik.",
        ]
    )

    if statistik is not None:
        status_proses = (
            "Parsial (dihentikan pengguna dengan Ctrl+C)"
            if statistik.terhenti_pengguna
            else "Selesai"
        )
        baris.extend(
            [
                "",
                "Statistik permintaan Google Suggest:",
                f"  - Status proses      : {status_proses}",
                f"  - Kueri direncanakan : {statistik.total_direncanakan}",
                f"  - Kueri diproses     : {statistik.total_diproses}",
                f"  - Request berhasil   : {statistik.berhasil}",
                f"  - Request gagal      : {statistik.gagal}",
                f"  - Total saran mentah : {statistik.total_saran_mentah}",
            ]
        )

    baris.extend(
        [
            "",
            "Peringatan kejujuran data: Skor Proksi (0-100) berasal dari sinyal autocomplete "
            "dan BUKAN volume pencarian asli; alat ini tidak pernah mengarang angka volume "
            "maupun CPC. Validasi tren naik-turun lewat tautan Google Trends, lalu impor "
            "ekspor Google Keyword Planner melalui --impor-kp untuk volume dan CPC asli.",
        ]
    )
    return "\n".join(baris)


def tulis_csv(
    hasil: Sequence[HasilKataKunci],
    aliran: TextIO,
    tautan_trends: str = "",
) -> None:
    """Menulis seluruh hasil kata kunci unik ke aliran teks berformat CSV.

    Kolom `tautan_trends` diisi pada baris teratas saja (baris peringkat 1) untuk
    perbandingan hingga 5 kata kunci skor prioritas teratas, dan kosong pada baris
    lainnya agar konsisten dan tidak mengulang URL panjang di setiap baris.
    """
    penulis = csv.writer(aliran)
    penulis.writerow(KOLOM_CSV)
    for indeks, item in enumerate(hasil):
        penulis.writerow(
            [
                item.kata_kunci,
                item.intent,
                item.halaman_target,
                f"{item.skor_prioritas:.1f}",
                f"{item.skor_proksi:.1f}",
                item.frekuensi,
                f"{item.posisi_rata_rata:.2f}",
                item.volume_asli,
                item.cpc_rendah,
                item.cpc_tinggi,
                item.sumber_data,
                "; ".join(item.kata_benih),
                tautan_trends if indeks == 0 else "",
            ]
        )


def simpan_csv(
    hasil: Sequence[HasilKataKunci],
    jalur_file: str | Path,
    tautan_trends: str = "",
) -> Path:
    """Menyimpan daftar hasil kata kunci unik ke file CSV UTF-8."""
    jalur = Path(jalur_file)
    if jalur.parent and str(jalur.parent) != ".":
        jalur.parent.mkdir(parents=True, exist_ok=True)

    with jalur.open("w", encoding="utf-8", newline="") as berkas:
        tulis_csv(hasil, berkas, tautan_trends=tautan_trends)
    return jalur


def validasi_negara(nilai: str) -> str:
    """Memvalidasi argumen kode negara CLI."""
    kode = nilai.strip().upper()
    if kode not in NEGARA_DIDUKUNG:
        daftar = ", ".join(NEGARA_DIDUKUNG)
        raise argparse.ArgumentTypeError(
            f"Negara '{nilai}' tidak didukung. Pilih salah satu: {daftar}."
        )
    return kode


def validasi_bahasa(nilai: str) -> str:
    """Memvalidasi argumen kode bahasa CLI."""
    kode = nilai.strip().lower()
    if not re.fullmatch(r"[a-z]{2}(?:-[a-z]{2})?", kode):
        raise argparse.ArgumentTypeError(
            f"Kode bahasa '{nilai}' tidak valid. Contoh yang valid: de, en, nl, fr, pl, it, es."
        )
    return kode


def validasi_rentang(nilai: str) -> str:
    """Memvalidasi argumen --rentang untuk tautan Google Trends."""
    kode = nilai.strip().lower()
    if kode not in PETA_RENTANG_TRENDS:
        daftar = ", ".join(RENTANG_DIDUKUNG)
        raise argparse.ArgumentTypeError(
            f"Rentang waktu '{nilai}' tidak didukung. Pilih salah satu: {daftar}."
        )
    return kode


def validasi_maks(nilai: str) -> int:
    """Memvalidasi argumen --maks agar berupa bilangan bulat positif."""
    try:
        angka = int(nilai)
    except ValueError as galat:
        raise argparse.ArgumentTypeError(
            f"Nilai --maks '{nilai}' harus berupa bilangan bulat positif."
        ) from galat
    if angka < 1:
        raise argparse.ArgumentTypeError("Nilai --maks harus minimal 1.")
    return angka


def buat_parser() -> argparse.ArgumentParser:
    """Membangun parser argumen baris perintah (CLI)."""
    parser = argparse.ArgumentParser(
        prog="riset-kata-kunci-jerman.py",
        description=(
            "Riset kata kunci Google Suggest untuk region Jerman/Eropa tanpa API key "
            "(standard library Python 3). Mendukung tautan Google Trends (--rentang), "
            "impor volume & CPC asli dari Google Keyword Planner (--impor-kp), "
            "pemetaan halaman target SEO, serta skor proksi & skor prioritas akhir."
        ),
    )
    parser.add_argument(
        "kata_benih",
        nargs="*",
        help=(
            "Kata kunci benih (boleh lebih dari satu, dipisahkan koma). "
            "Contoh: 'kaffeevollautomat, espressomaschine'."
        ),
    )
    parser.add_argument(
        "--negara",
        default="DE",
        type=validasi_negara,
        help=(
            "Kode negara target untuk parameter gl Google Suggest dan geo Trends "
            f"(default: DE; pilihan: {', '.join(NEGARA_DIDUKUNG)})."
        ),
    )
    parser.add_argument(
        "--bahasa",
        default=None,
        type=validasi_bahasa,
        help=(
            "Kode bahasa untuk parameter hl Google Suggest. Default otomatis "
            "mengikuti --negara (DE/AT/CH->de, NL->nl, FR->fr, PL->pl, "
            "IT->it, ES->es, GB->en), dapat ditimpa."
        ),
    )
    parser.add_argument(
        "--rentang",
        default=RENTANG_DEFAULT,
        type=validasi_rentang,
        help=(
            "Rentang waktu untuk tautan perbandingan Google Trends "
            f"(default: {RENTANG_DEFAULT}; pilihan: {', '.join(RENTANG_DIDUKUNG)}). "
            "Autocomplete tidak punya data waktu; baca tren naik-turun manual di Trends."
        ),
    )
    parser.add_argument(
        "--impor-kp",
        metavar="FILE_CSV",
        default=None,
        help=(
            "Impor file CSV ekspor Google Keyword Planner untuk menggabungkan "
            "volume_asli, cpc_rendah, dan cpc_tinggi (toleran koma/titik koma/tab "
            "serta header EN/ID/DE)."
        ),
    )
    parser.add_argument(
        "--maks",
        default=MAKS_BARIS_TABEL_DEFAULT,
        type=validasi_maks,
        metavar="N",
        help=(
            "Batas maksimum baris yang ditampilkan pada tabel terminal "
            f"(default: {MAKS_BARIS_TABEL_DEFAULT})."
        ),
    )
    parser.add_argument(
        "--out",
        metavar="FILE_CSV",
        help=(
            "Simpan seluruh hasil kata kunci unik ke file CSV UTF-8 "
            f"(kolom: {', '.join(KOLOM_CSV)})."
        ),
    )
    parser.add_argument(
        "--tanpa-alfabet",
        action="store_true",
        help="Matikan ekspansi huruf a-z pada kata benih.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Jalankan pengujian mandiri offline (tanpa jaringan) lalu keluar.",
    )
    return parser


def jalankan_self_test() -> bool:
    """Menjalankan pengujian mandiri offline secara menyeluruh tanpa koneksi jaringan.

    Menguji:
    - Klasifikasi 5 kelas intent (Jerman + Inggris), batas kata, & prioritas multi-cocok
    - Pemetaan halaman_target SEO untuk seluruh 5 kelas intent
    - Normalisasi, deduplikasi, frekuensi, posisi rata-rata, dan kata benih asal
    - Skor proksi 0-100 dan skor prioritas akhir (long tail, bobot intent, volume asli)
    - Pemetaan bahasa default per negara, --rentang, dan override argumen CLI
    - Pemetaan --rentang ke parameter Google Trends dan pembuatan tautan Trends
    - Ekspansi kueri termasuk tahun berjalan/berikutnya & frasa musim Jerman
    - Parser impor Google Keyword Planner (3 varian bahasa EN/ID/DE + pemisah + metadata)
    - Penggabungan data KP, kejujuran data (tanpa CPC tebakan), & sumber_data
    - Penguraian JSON mock, tabel, ringkasan SEO, dan format 13 kolom CSV
    """
    semua_lulus = True
    jumlah_lulus = 0
    jumlah_total = 0

    def periksa(nama: str, kondisi: bool, detail: str = "") -> None:
        nonlocal semua_lulus, jumlah_lulus, jumlah_total
        jumlah_total += 1
        if kondisi:
            jumlah_lulus += 1
            print(f"[LULUS] {nama}")
        else:
            semua_lulus = False
            info = f" ({detail})" if detail else ""
            print(f"[GAGAL] {nama}{info}")

    print("Menjalankan self-test offline riset-kata-kunci-jerman.py...")

    # 1. Pengujian klasifikasi 5 kelas intent (Jerman + Inggris + batas kata + prioritas).
    kasus_intent: list[tuple[str, str]] = [
        # Transaksional (Jerman)
        ("kaffeevollautomat kaufen", "transaksional"),
        ("kaffeevollautomat preis", "transaksional"),
        ("kaffeevollautomat online bestellen", "transaksional"),
        ("kaffeevollautomat shop berlin", "transaksional"),
        ("kaffeevollautomat onlineshop", "transaksional"),
        ("kaffeevollautomat angebot media markt", "transaksional"),
        ("kaffeevollautomat günstig", "transaksional"),
        ("kaffeevollautomat günstige modelle", "transaksional"),
        ("kaffeevollautomat rabatt", "transaksional"),
        # Transaksional (Inggris)
        ("buy espresso machine uk", "transaksional"),
        ("espresso machine price", "transaksional"),
        ("cheap espresso machine", "transaksional"),
        ("order coffee beans online", "transaksional"),
        ("espresso machine deal", "transaksional"),
        # Lokal (Jerman + Inggris)
        ("kaffeerösterei in der nähe", "lokal"),
        ("espresso reparatur in der nähe", "lokal"),
        ("coffee roaster near me", "lokal"),
        ("espresso machine repair near me", "lokal"),
        # Pertimbangan (Jerman)
        ("beste kaffeevollautomat 2026", "pertimbangan"),
        ("besten kaffeevollautomaten im überblick", "pertimbangan"),
        ("kaffeevollautomat test stiftung warentest", "pertimbangan"),
        ("kaffeevollautomat vergleich", "pertimbangan"),
        ("kaffeevollautomat erfahrungen", "pertimbangan"),
        ("kaffeevollautomat bewertung", "pertimbangan"),
        ("kaffeevollautomat alternative zu jura", "pertimbangan"),
        # Pertimbangan (Inggris)
        ("best espresso machine 2026", "pertimbangan"),
        ("espresso machine review", "pertimbangan"),
        ("espresso vs filter coffee", "pertimbangan"),
        ("espresso vs. drip coffee", "pertimbangan"),
        ("nespresso alternative pods", "pertimbangan"),
        # Informasional (Jerman)
        ("wie kaffeevollautomat reinigen", "informasional"),
        ("was ist ein kaffeevollautomat", "informasional"),
        ("warum kaffeevollautomat entkalken", "informasional"),
        ("kaffeevollautomat anleitung", "informasional"),
        ("kaffeevollautomat bedienungsanleitung", "informasional"),
        ("kaffeevollautomat erklärung mahlgrad", "informasional"),
        # Informasional (Inggris)
        ("how to clean espresso machine", "informasional"),
        ("what is a burr grinder", "informasional"),
        ("why espresso tastes sour", "informasional"),
        ("espresso extraction guide", "informasional"),
        # Umum & verifikasi batas kata (anti salah cocok sebagian kata)
        ("kaffeevollautomat siemens", "umum"),
        ("waschmaschine siemens", "umum"),
        ("wien hotel zentrum", "umum"),
        ("workshop berlin", "umum"),
        ("idealo kaffeevollautomat", "umum"),
        ("whatsapp web login", "umum"),
        ("latest coffee trends", "umum"),
        ("border collie welpen", "umum"),
        ("showroom münchen", "umum"),
        ("preview kaffee messe", "umum"),
        # Prioritas multi-cocok: transaksional > lokal > pertimbangan > informasional
        ("kaffeevollautomat kaufen in der nähe", "transaksional"),
        ("buy coffee beans near me", "transaksional"),
        ("beste kaffeevollautomat kaufen", "transaksional"),
        ("best espresso machine price", "transaksional"),
        ("best coffee shop review near me", "transaksional"),
        ("how to buy cheap espresso machine", "transaksional"),
        ("beste bäckerei in der nähe", "lokal"),
        ("best coffee cafe review near me", "lokal"),
        ("wo kaffee in der nähe", "lokal"),
        ("how to find coffee roaster near me", "lokal"),
        ("wie beste kaffeevollautomat test", "pertimbangan"),
        ("what is the best espresso machine review", "pertimbangan"),
    ]
    gagal_intent = [
        f"'{kata}' -> aktual '{klasifikasi_intent(kata)}', harapan '{harapan}'"
        for kata, harapan in kasus_intent
        if klasifikasi_intent(kata) != harapan
    ]
    periksa(
        "Klasifikasi intent 5 kelas (Jerman + Inggris), batas kata, dan prioritas",
        len(gagal_intent) == 0,
        "; ".join(gagal_intent),
    )

    # 2. Pengujian pemetaan halaman_target per kelas intent.
    harapan_halaman = {
        "transaksional": "halaman produk/harga",
        "pertimbangan": "halaman perbandingan/review",
        "informasional": "artikel panduan",
        "lokal": "halaman lokasi",
        "umum": "halaman kategori/topik",
    }
    gagal_halaman = [
        f"{kelas} -> aktual '{tentukan_halaman_target(kelas)}', harapan '{target}'"
        for kelas, target in harapan_halaman.items()
        if tentukan_halaman_target(kelas) != target
    ]
    periksa(
        "Pemetaan halaman_target SEO untuk 5 kelas intent",
        len(gagal_halaman) == 0
        and tentukan_halaman_target("tidak_dikenal") == "halaman kategori/topik",
        "; ".join(gagal_halaman),
    )

    # 3. Pengujian normalisasi, deduplikasi, frekuensi, posisi rata-rata, kata benih asal.
    observasi_mock = [
        ObservasiSaran("Kaffeevollautomat Kaufen", "kaffeevollautomat", 1),
        ObservasiSaran("  kaffeevollautomat   kaufen ", "kaffeevollautomat", 2),
        ObservasiSaran("kaffeevollautomat kaufen", "espressomaschine", 3),
        ObservasiSaran("kaffeevollautomat günstig online kaufen", "kaffeevollautomat", 1),
        ObservasiSaran("kaffeevollautomat günstig online kaufen", "kaffeevollautomat", 2),
        ObservasiSaran("kaffee in der nähe", "kaffeevollautomat", 2),
        ObservasiSaran("kaffee in der nähe", "kaffeevollautomat", 4),
        ObservasiSaran("beste kaffeevollautomat", "kaffeevollautomat", 1),
        ObservasiSaran("BESTE  kaffeevollautomat", "kaffeevollautomat", 3),
        ObservasiSaran("wie kaffeevollautomat reinigen", "kaffeevollautomat", 5),
        ObservasiSaran("kaffeevollautomat", "kaffeevollautomat", 1),
        ObservasiSaran("kaffeevollautomat siemens", "kaffeevollautomat", 8),
        ObservasiSaran("   ", "kaffeevollautomat", 1),
        ObservasiSaran("", "kaffeevollautomat", 2),
    ]
    hasil_agregasi = agregasi_kata_kunci(observasi_mock)
    peta_hasil = {item.kata_kunci: item for item in hasil_agregasi}

    cek_dedup = (
        len(hasil_agregasi) == 7
        and "kaffeevollautomat kaufen" in peta_hasil
        and peta_hasil["kaffeevollautomat kaufen"].frekuensi == 3
        and peta_hasil["kaffeevollautomat kaufen"].posisi_rata_rata == 2.0
        and peta_hasil["kaffeevollautomat kaufen"].kata_benih
        == ("kaffeevollautomat", "espressomaschine")
        and peta_hasil["kaffeevollautomat kaufen"].halaman_target == "halaman produk/harga"
        and peta_hasil["kaffee in der nähe"].frekuensi == 2
        and peta_hasil["kaffee in der nähe"].posisi_rata_rata == 3.0
        and peta_hasil["kaffee in der nähe"].halaman_target == "halaman lokasi"
        and peta_hasil["beste kaffeevollautomat"].frekuensi == 2
        and peta_hasil["beste kaffeevollautomat"].posisi_rata_rata == 2.0
        and all(
            item.sumber_data == SUMBER_DATA_PROKSI
            and item.volume_asli == ""
            and item.cpc_rendah == ""
            and item.cpc_tinggi == ""
            for item in hasil_agregasi
        )
    )
    periksa(
        "Deduplikasi, normalisasi, metrik, halaman_target, dan status proksi tanpa impor KP",
        cek_dedup,
        f"jumlah={len(hasil_agregasi)}",
    )

    # 4. Pengujian skor proksi: konstanta bobot, rentang 0-100, sensitivitas terkendali.
    total_bobot = BOBOT_SKOR_FREKUENSI + BOBOT_SKOR_POSISI + BOBOT_SKOR_INTENT
    urutan_bobot_intent = (
        BOBOT_INTENT["transaksional"]
        > BOBOT_INTENT["lokal"]
        > BOBOT_INTENT["pertimbangan"]
        > BOBOT_INTENT["informasional"]
        > BOBOT_INTENT["umum"]
    )
    semua_proksi_valid = all(
        0.0 <= item.skor_proksi <= 100.0 for item in hasil_agregasi
    )
    skor_per_intent = [
        hitung_skor_proksi(3, 10, 2.0, kelas) for kelas in URUTAN_INTENT
    ]
    urutan_skor_intent = all(
        skor_per_intent[i] > skor_per_intent[i + 1]
        for i in range(len(skor_per_intent) - 1)
    )
    skor_frek_tinggi = hitung_skor_proksi(8, 10, 3.0, "pertimbangan")
    skor_frek_rendah = hitung_skor_proksi(2, 10, 3.0, "pertimbangan")
    skor_pos_atas = hitung_skor_proksi(3, 10, 1.0, "pertimbangan")
    skor_pos_bawah = hitung_skor_proksi(3, 10, 9.0, "pertimbangan")
    skor_ekstrem_maks = hitung_skor_proksi(50, 50, 1.0, "transaksional")
    skor_ekstrem_min = hitung_skor_proksi(1, 50, 25.0, "umum")

    periksa(
        "Skor proksi dalam rentang 0-100, konsistensi bobot, dan sensitivitas metrik",
        abs(total_bobot - 1.0) < 1e-9
        and urutan_bobot_intent
        and semua_proksi_valid
        and urutan_skor_intent
        and skor_frek_tinggi > skor_frek_rendah
        and skor_pos_atas > skor_pos_bawah
        and 0.0 <= skor_ekstrem_min <= skor_ekstrem_maks <= 100.0,
        f"skor_intent={skor_per_intent}, ekstrem=({skor_ekstrem_min}, {skor_ekstrem_maks})",
    )

    # 5. Pengujian skor prioritas akhir: rentang 0-100, long tail, bobot intent, & urutan.
    semua_prio_rentang = all(
        0.0 <= item.skor_prioritas <= 100.0 for item in hasil_agregasi
    )
    terurut_prio_menurun = all(
        hasil_agregasi[i].skor_prioritas >= hasil_agregasi[i + 1].skor_prioritas
        for i in range(len(hasil_agregasi) - 1)
    )
    prio_long_tail = hitung_skor_prioritas(
        80.0, "transaksional", "kaffeevollautomat günstig kaufen"
    )
    prio_dua_kata = hitung_skor_prioritas(
        80.0, "transaksional", "kaffeevollautomat kaufen"
    )
    prio_satu_kata = hitung_skor_prioritas(80.0, "transaksional", "kaffeevollautomat")
    prio_per_intent = [
        hitung_skor_prioritas(80.0, kelas, "beste kaffeevollautomat test")
        for kelas in URUTAN_INTENT
    ]
    urutan_prio_intent = all(
        prio_per_intent[i] > prio_per_intent[i + 1]
        for i in range(len(prio_per_intent) - 1)
    )
    vol_norm_tinggi = normalisasi_volume_asli(12100.0, 12100.0)
    vol_norm_sedang = normalisasi_volume_asli(1500.0, 12100.0)
    vol_norm_rendah = normalisasi_volume_asli(100.0, 12100.0)
    vol_norm_nol = normalisasi_volume_asli(0.0, 12100.0)
    prio_ekstrem_maks = hitung_skor_prioritas(
        100.0, "transaksional", "kaffeevollautomat online günstig kaufen"
    )
    prio_ekstrem_min = hitung_skor_prioritas(0.0, "umum", "kaffee")

    periksa(
        "Skor prioritas akhir: rentang 0-100, bonus long tail (>=3 kata), penalti 1 kata, & urutan",
        semua_prio_rentang
        and terurut_prio_menurun
        and faktor_peluang_long_tail("a b c") == FAKTOR_LONG_TAIL_PANJANG
        and faktor_peluang_long_tail("a b") == FAKTOR_LONG_TAIL_SEDANG
        and faktor_peluang_long_tail("a") == FAKTOR_LONG_TAIL_PENDEK
        and prio_long_tail > prio_dua_kata > prio_satu_kata
        and urutan_prio_intent
        and vol_norm_tinggi > vol_norm_sedang > vol_norm_rendah > vol_norm_nol == 0.0
        and prio_ekstrem_min == 0.0
        and prio_ekstrem_maks == 100.0,
        (
            f"lt=({prio_satu_kata}, {prio_dua_kata}, {prio_long_tail}), "
            f"intent={prio_per_intent}, ekstrem=({prio_ekstrem_min}, {prio_ekstrem_maks})"
        ),
    )

    # 6. Pengujian pemetaan --rentang ke parameter Trends & pembuatan tautan Google Trends.
    harapan_rentang = {
        "7d": "now 7-d",
        "30d": "today 1-m",
        "90d": "today 3-m",
        "12m": "today 12-m",
        "5y": "today 5-y",
    }
    gagal_rentang = [
        f"{kode} -> aktual '{parameter_date_trends(kode)}', harapan '{param}'"
        for kode, param in harapan_rentang.items()
        if parameter_date_trends(kode) != param
    ]
    daftar_7_kata = [
        "kaffeevollautomat kaufen",
        "kaffeevollautomat günstig",
        "kaffee in der nähe",
        "beste kaffeevollautomat",
        "wie kaffeevollautomat reinigen",
        "kaffeevollautomat siemens",
        "kaffeevollautomat test",
    ]
    tautan_uji = buat_tautan_trends(daftar_7_kata, negara="DE", rentang="90d")
    tautan_7d = buat_tautan_trends(["espresso machine"], negara="GB", rentang="7d")
    url_terurai = urllib.parse.urlparse(tautan_uji)
    qs_terurai = urllib.parse.parse_qs(url_terurai.query)
    istilah_q = qs_terurai.get("q", [""])[0].split(",")
    rentang_salah_ditolak = False
    try:
        parameter_date_trends("2y")
    except ValueError:
        rentang_salah_ditolak = True

    periksa(
        "Pemetaan --rentang ke parameter Google Trends dan pembuatan tautan (maks 5 kata ter-encode)",
        len(gagal_rentang) == 0
        and rentang_salah_ditolak
        and url_terurai.scheme == "https"
        and url_terurai.netloc == "trends.google.com"
        and url_terurai.path == "/trends/explore"
        and qs_terurai.get("geo") == ["DE"]
        and qs_terurai.get("date") == ["today 3-m"]
        and len(istilah_q) == 5
        and istilah_q == daftar_7_kata[:5]
        and "%2C" in url_terurai.query
        and "geo=GB" in tautan_7d
        and "date=now%207-d" in tautan_7d
        and buat_tautan_trends([], negara="DE", rentang="12m") == "",
        f"gagal_rentang={gagal_rentang}, tautan={tautan_uji}",
    )

    # 7. Pengujian pemetaan bahasa default 9 negara dan opsi CLI (--bahasa/--maks/--rentang/--impor-kp).
    harapan_pemetaan = {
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
    gagal_pemetaan = [
        f"{neg} -> aktual '{bahasa_default_negara(neg)}', harapan '{bhs}'"
        for neg, bhs in harapan_pemetaan.items()
        if bahasa_default_negara(neg) != bhs
    ]
    parser = buat_parser()
    args_default = parser.parse_args(["kaffee"])
    args_gb = parser.parse_args(["coffee", "--negara", "GB", "--rentang", "5y"])
    args_override = parser.parse_args(
        [
            "café",
            "--negara",
            "CH",
            "--bahasa",
            "fr",
            "--maks",
            "25",
            "--rentang",
            "30d",
            "--impor-kp",
            "contoh-kp.csv",
        ]
    )
    cek_cli = (
        len(gagal_pemetaan) == 0
        and set(NEGARA_DIDUKUNG) == set(harapan_pemetaan.keys())
        and args_default.negara == "DE"
        and args_default.rentang == "12m"
        and args_default.impor_kp is None
        and tentukan_bahasa(args_default.negara, args_default.bahasa) == "de"
        and args_default.maks == 100
        and tentukan_bahasa(args_gb.negara, args_gb.bahasa) == "en"
        and args_gb.rentang == "5y"
        and tentukan_bahasa(args_override.negara, args_override.bahasa) == "fr"
        and args_override.maks == 25
        and args_override.rentang == "30d"
        and args_override.impor_kp == "contoh-kp.csv"
    )
    periksa(
        "Pemetaan bahasa 9 negara dan argumen CLI (--bahasa/--maks/--rentang/--impor-kp)",
        cek_cli,
        "; ".join(gagal_pemetaan) if gagal_pemetaan else "ketidaksesuaian argumen CLI",
    )

    # 8. Pengujian ekspansi kueri offline (termasuk tahun berjalan/berikutnya & musim DE).
    tahun_uji = 2026
    kueri_de = bangun_daftar_kueri(
        ["kaffee"], bahasa="de", tanpa_alfabet=False, tahun_acuan=tahun_uji
    )
    teks_de = {item.kueri for item in kueri_de}
    cek_de = (
        len(kueri_de) == 1 + 26 + 17 + 2 + 2
        and "kaffee a" in teks_de
        and "kaffee z" in teks_de
        and "wie kaffee" in teks_de
        and "besten kaffee" in teks_de
        and "kaffee günstig" in teks_de
        and "kaffee bewertung" in teks_de
        and "kaffee anleitung" in teks_de
        and "kaffee in der nähe" in teks_de
        and "kaffee 2026" in teks_de
        and "kaffee 2027" in teks_de
        and "kaffee im winter" in teks_de
        and "kaffee im sommer" in teks_de
    )
    periksa(
        "Ekspansi kueri bahasa Jerman ('de'): benih + 26 alfabet + 17 intent + 2 tahun + 2 musim",
        cek_de,
        f"jumlah={len(kueri_de)}",
    )

    kueri_en = bangun_daftar_kueri(
        ["coffee"], bahasa="en", tanpa_alfabet=False, tahun_acuan=tahun_uji
    )
    teks_en = {item.kueri for item in kueri_en}
    cek_en = (
        len(kueri_en) == 1 + 26 + 10 + 2
        and "coffee a" in teks_en
        and "how coffee" in teks_en
        and "best coffee" in teks_en
        and "buy coffee" in teks_en
        and "cheap coffee" in teks_en
        and "coffee price" in teks_en
        and "coffee review" in teks_en
        and "coffee vs" in teks_en
        and "coffee near me" in teks_en
        and "coffee 2026" in teks_en
        and "coffee 2027" in teks_en
        and "coffee im winter" not in teks_en
        and "coffee im sommer" not in teks_en
    )
    periksa(
        "Ekspansi kueri bahasa Inggris ('en'): benih + 26 alfabet + 10 intent + 2 tahun (tanpa musim DE)",
        cek_en,
        f"jumlah={len(kueri_en)}",
    )

    kueri_de_tanpa_alfa = bangun_daftar_kueri(
        ["kaffee"], bahasa="de", tanpa_alfabet=True, tahun_acuan=tahun_uji
    )
    kueri_nl = bangun_daftar_kueri(
        ["koffie"], bahasa="nl", tanpa_alfabet=False, tahun_acuan=tahun_uji
    )
    kueri_fr_tanpa_alfa = bangun_daftar_kueri(
        ["café"], bahasa="fr", tanpa_alfabet=True, tahun_acuan=tahun_uji
    )
    periksa(
        "Opsi --tanpa-alfabet dan bahasa lain (tetap menyertakan pemicu tahun, tanpa musim DE)",
        len(kueri_de_tanpa_alfa) == 1 + 17 + 2 + 2
        and len(kueri_nl) == 1 + 26 + 2
        and [k.kueri for k in kueri_fr_tanpa_alfa] == ["café", "café 2026", "café 2027"],
        (
            f"de_tanpa_alfa={len(kueri_de_tanpa_alfa)}, "
            f"nl={len(kueri_nl)}, fr_tanpa_alfa={[k.kueri for k in kueri_fr_tanpa_alfa]}"
        ),
    )

    # 9. Pengujian parser impor Keyword Planner dengan 3 varian bahasa (EN/TSV, ID/CSV, DE/Semicolon).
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
    csv_kp_id_koma = (
        "Statistik Kata Kunci 2026-12-01\n"
        "1 Des 2025 - 30 Nov 2026\n"
        "Kata kunci,Mata uang,Rata-rata penelusuran bulanan,Persaingan,"
        "Tawaran bagian atas halaman (rentang rendah),"
        "Tawaran bagian atas halaman (rentang tinggi)\n"
        '"kaffeevollautomat kaufen",IDR,"12.100",Tinggi,"Rp 7.500,50","Rp 28.000,00"\n'
        '"kaffee in der nähe",IDR,"1.000 - 10.000",Sedang,"4.200","15.500"\n'
    )
    csv_kp_de_titikkoma = (
        "\ufeffKeyword-Statistiken 2026-12-01 um 10:00\n"
        "1. Dez. 2025 - 30. Nov. 2026\n"
        "Suchbegriff;Währung;Durchschnittliche monatliche Suchanfragen;Wettbewerb;"
        "Gebot für obere Positionen (niedriger Bereich);"
        "Gebot für obere Positionen (hoher Bereich)\n"
        "kaffeevollautomat günstig online kaufen;EUR;4.400;Hoch;0,52 €;2,10 €\n"
        "kaffeevollautomat;EUR;49.500;Hoch;0,65 €;2,40 €\n"
    )
    kp_en = urai_csv_keyword_planner(csv_kp_en_tab)
    kp_id = urai_csv_keyword_planner(csv_kp_id_koma)
    kp_de = urai_csv_keyword_planner(csv_kp_de_titikkoma)
    kp_utf16 = urai_csv_keyword_planner(
        _dekode_bytes_csv_kp(csv_kp_en_tab.encode("utf-16"))
    )

    header_rusak_ditolak = False
    try:
        urai_csv_keyword_planner("KolomA,KolomB\n1,2\n")
    except ValueError:
        header_rusak_ditolak = True

    cek_parser_kp = (
        # Inggris (tab + metadata)
        "kaffeevollautomat kaufen" in kp_en
        and kp_en["kaffeevollautomat kaufen"].volume_asli == "12100"
        and kp_en["kaffeevollautomat kaufen"].volume_numerik == 12100.0
        and kp_en["kaffeevollautomat kaufen"].cpc_rendah == "0.45"
        and kp_en["kaffeevollautomat kaufen"].cpc_tinggi == "1.85"
        and kp_en["beste kaffeevollautomat"].volume_asli == "1K - 10K"
        and kp_en["beste kaffeevollautomat"].volume_numerik is not None
        and 3000.0 < kp_en["beste kaffeevollautomat"].volume_numerik < 3300.0
        and kp_en["wie kaffeevollautomat reinigen"].volume_asli == "2400"
        and kp_en["wie kaffeevollautomat reinigen"].cpc_rendah == ""
        and kp_en["wie kaffeevollautomat reinigen"].cpc_tinggi == ""
        and not kp_en["kaffeevollautomat siemens"].ada_data
        # Indonesia (koma + metadata + Rp)
        and kp_id["kaffeevollautomat kaufen"].volume_asli == "12100"
        and kp_id["kaffeevollautomat kaufen"].cpc_rendah == "7500.50"
        and kp_id["kaffeevollautomat kaufen"].cpc_tinggi == "28000.00"
        and kp_id["kaffee in der nähe"].volume_asli == "1.000 - 10.000"
        and kp_id["kaffee in der nähe"].cpc_rendah == "4200.00"
        and kp_id["kaffee in der nähe"].cpc_tinggi == "15500.00"
        # Jerman (titik koma + BOM + metadata + € + umlaut)
        and kp_de["kaffeevollautomat günstig online kaufen"].volume_asli == "4400"
        and kp_de["kaffeevollautomat günstig online kaufen"].cpc_rendah == "0.52"
        and kp_de["kaffeevollautomat günstig online kaufen"].cpc_tinggi == "2.10"
        and kp_de["kaffeevollautomat"].volume_asli == "49500"
        and kp_de["kaffeevollautomat"].cpc_rendah == "0.65"
        and kp_de["kaffeevollautomat"].cpc_tinggi == "2.40"
        # UTF-16 BOM decode & penolakan header tidak valid
        and kp_utf16 == kp_en
        and header_rusak_ditolak
    )
    periksa(
        "Parser impor Keyword Planner (EN/tab, ID/koma, DE/titik koma, metadata, UTF-16 BOM)",
        cek_parser_kp,
        f"en={list(kp_en.keys())}, id={list(kp_id.keys())}, de={list(kp_de.keys())}",
    )

    # 10. Pengujian penggabungan data Keyword Planner ke hasil & kejujuran sumber_data.
    hasil_dengan_kp = gabungkan_data_keyword_planner(hasil_agregasi, kp_en)
    peta_kp = {item.kata_kunci: item for item in hasil_dengan_kp}
    terurut_kp = all(
        hasil_dengan_kp[i].skor_prioritas >= hasil_dengan_kp[i + 1].skor_prioritas
        for i in range(len(hasil_dengan_kp) - 1)
    )
    jumlah_sumber_kp = sum(
        1 for item in hasil_dengan_kp if item.sumber_data == SUMBER_DATA_KP
    )
    # Uji pengaruh volume asli ternormalisasi terhadap skor_prioritas pada intent & panjang kata sama.
    kp_perbandingan_vol = {
        "kaffeevollautomat kaufen": DataKeywordPlanner(
            kata_kunci="kaffeevollautomat kaufen",
            volume_asli="20000",
            volume_numerik=20000.0,
        ),
        "kaffeevollautomat günstig online kaufen": DataKeywordPlanner(
            kata_kunci="kaffeevollautomat günstig online kaufen",
            volume_asli="50",
            volume_numerik=50.0,
        ),
    }
    hasil_vol_uji = gabungkan_data_keyword_planner(hasil_agregasi, kp_perbandingan_vol)
    peta_vol_uji = {item.kata_kunci: item for item in hasil_vol_uji}
    vol_tinggi_unggul = (
        peta_vol_uji["kaffeevollautomat kaufen"].skor_prioritas
        > peta_vol_uji["kaffeevollautomat günstig online kaufen"].skor_prioritas
    )
    # Uji pengenalan varian header Jerman alternatif (auf der Seite / Durchschn.).
    varian_header_de = (
        _identifikasi_peran_kolom("Durchschn. Suchanfragen pro Monat") == "volume"
        and _identifikasi_peran_kolom(
            "Gebot für obere Positionen auf der Seite (niedriger Bereich)"
        )
        == "cpc_rendah"
        and _identifikasi_peran_kolom(
            "Gebot für obere Positionen auf der Seite (hoher Bereich)"
        )
        == "cpc_tinggi"
    )
    cek_gabung_kp = (
        len(hasil_dengan_kp) == len(hasil_agregasi)
        and terurut_kp
        and jumlah_sumber_kp == 3
        and vol_tinggi_unggul
        and varian_header_de
        and all(0.0 <= item.skor_prioritas <= 100.0 for item in hasil_dengan_kp)
        and peta_kp["kaffeevollautomat kaufen"].sumber_data == SUMBER_DATA_KP
        and peta_kp["kaffeevollautomat kaufen"].volume_asli == "12100"
        and peta_kp["kaffeevollautomat kaufen"].cpc_rendah == "0.45"
        and peta_kp["kaffeevollautomat kaufen"].cpc_tinggi == "1.85"
        and peta_kp["beste kaffeevollautomat"].sumber_data == SUMBER_DATA_KP
        and peta_kp["beste kaffeevollautomat"].volume_asli == "1K - 10K"
        and peta_kp["wie kaffeevollautomat reinigen"].sumber_data == SUMBER_DATA_KP
        and peta_kp["wie kaffeevollautomat reinigen"].cpc_rendah == ""
        and peta_kp["wie kaffeevollautomat reinigen"].cpc_tinggi == ""
        # Tidak cocok di KP atau semua nilai '-' harus tetap 'proksi' & kolom kosong
        and peta_kp["kaffee in der nähe"].sumber_data == SUMBER_DATA_PROKSI
        and peta_kp["kaffee in der nähe"].volume_asli == ""
        and peta_kp["kaffee in der nähe"].cpc_rendah == ""
        and peta_kp["kaffeevollautomat siemens"].sumber_data == SUMBER_DATA_PROKSI
        and peta_kp["kaffeevollautomat siemens"].volume_asli == ""
        and peta_kp["kaffeevollautomat siemens"].cpc_tinggi == ""
    )
    periksa(
        "Penggabungan data Keyword Planner ternormalisasi, sumber_data, dan tanpa CPC tebakan",
        cek_gabung_kp,
        f"terisi_kp={jumlah_sumber_kp}, terurut={terurut_kp}, vol_unggul={vol_tinggi_unggul}",
    )

    # 11. Pengujian penguraian JSON mock, kata benih koma, tabel, ringkasan SEO, dan 13 kolom CSV.
    contoh_json = json.dumps(
        ["kaffee", ["kaffee günstig kaufen", "kaffeevollautomat größe", "kaffee süß"]]
    )
    hasil_parse = urai_respons_suggest(contoh_json)
    benih_terurai = urai_kata_benih(
        ["kaffeevollautomat,", "espresso", "maschine,", "kaffeevollautomat"]
    )

    tautan_csv = buat_tautan_trends(
        [item.kata_kunci for item in hasil_dengan_kp[:MAKS_KATA_TRENDS]],
        negara="DE",
        rentang="12m",
    )
    tabel_proksi = format_tabel(hasil_agregasi, maks_baris=2)
    tabel_kp = format_tabel(hasil_dengan_kp, maks_baris=3)
    ringkasan_teks = format_ringkasan(
        hasil_dengan_kp,
        statistik=StatistikRequest(
            total_direncanakan=10,
            total_diproses=10,
            berhasil=9,
            gagal=1,
            total_saran_mentah=len(observasi_mock),
        ),
        negara="DE",
        bahasa="de",
        rentang="12m",
        tautan_trends=tautan_csv,
        file_impor_kp="mock-kp.csv",
        total_baris_kp=len(kp_en),
    )
    penampung_csv = io.StringIO()
    tulis_csv(hasil_dengan_kp, penampung_csv, tautan_trends=tautan_csv)
    baris_csv = list(csv.reader(io.StringIO(penampung_csv.getvalue())))
    idx_trends = KOLOM_CSV.index("tautan_trends")
    idx_sumber = KOLOM_CSV.index("sumber_data")
    idx_halaman = KOLOM_CSV.index("halaman_target")

    cek_output = (
        hasil_parse
        == ["kaffee günstig kaufen", "kaffeevollautomat größe", "kaffee süß"]
        and benih_terurai == ["kaffeevollautomat", "espresso maschine"]
        and "Skor Prioritas" in tabel_proksi
        and "Skor Proksi" in tabel_proksi
        and "dibatasi --maks 2" in tabel_proksi
        and "Vol Asli" in tabel_kp
        and "CPC" in tabel_kp
        and "Terisi data asli KP    : 3 dari 7 kata kunci" in ringkasan_teks
        and tautan_csv in ringkasan_teks
        and "Rekomendasi SEO & Peta Halaman Target:" in ringkasan_teks
        and "Anti kanibalisasi (Satu Intent Satu Halaman)" in ringkasan_teks
        and "Bukti pengalaman asli" in ringkasan_teks
        and "halaman produk/harga" in ringkasan_teks
        and "10 Teratas Transaksional" in ringkasan_teks
        and "10 Teratas Pertimbangan" in ringkasan_teks
        and "Request berhasil   : 9" in ringkasan_teks
        and "Request gagal      : 1" in ringkasan_teks
        and tuple(baris_csv[0]) == KOLOM_CSV
        and len(baris_csv) == 1 + len(hasil_dengan_kp)
        and baris_csv[1][idx_trends] == tautan_csv
        and all(baris[idx_trends] == "" for baris in baris_csv[2:])
        and all(
            baris[idx_sumber] in (SUMBER_DATA_KP, SUMBER_DATA_PROKSI)
            for baris in baris_csv[1:]
        )
        and all(
            baris[idx_halaman] in HALAMAN_TARGET_INTENT.values()
            for baris in baris_csv[1:]
        )
    )
    periksa(
        "JSON mock (ä/ö/ü/ß), tabel, ringkasan SEO + Trends + KP, dan 13 kolom CSV",
        cek_output,
        f"header_csv={baris_csv[0] if baris_csv else []}",
    )

    status_akhir = "LULUS" if semua_lulus else "GAGAL"
    print(f"Ringkasan self-test: {jumlah_lulus}/{jumlah_total} pengujian {status_akhir}.")
    return semua_lulus


def main(argv: Sequence[str] | None = None) -> int:
    """Titik masuk utama program CLI."""
    parser = buat_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        return 0 if jalankan_self_test() else 1

    daftar_benih = urai_kata_benih(args.kata_benih)
    if not daftar_benih:
        parser.error(
            "Masukkan minimal satu kata benih (atau gunakan --self-test untuk uji offline)."
        )

    data_kp: dict[str, DataKeywordPlanner] | None = None
    if args.impor_kp:
        try:
            data_kp = muat_file_keyword_planner(args.impor_kp)
        except (OSError, ValueError) as galat:
            print(
                f"[Galat] Gagal memuat file Keyword Planner '{args.impor_kp}': {galat}",
                file=sys.stderr,
            )
            return 1

    bahasa_aktif = tentukan_bahasa(args.negara, args.bahasa)
    pemicu_tahun = buat_pemicu_tahun()
    daftar_kueri = bangun_daftar_kueri(
        daftar_benih,
        bahasa=bahasa_aktif,
        tanpa_alfabet=args.tanpa_alfabet,
    )

    bahasa_utama = kode_bahasa_utama(bahasa_aktif)
    komponen_ekspansi: list[str] = []
    if not args.tanpa_alfabet:
        komponen_ekspansi.append("alfabet a-z")
    if bahasa_utama in ("de", "en"):
        komponen_ekspansi.append(f"pemicu intent '{bahasa_utama}'")
    komponen_ekspansi.append(f"tahun ({'/'.join(pemicu_tahun)})")
    if bahasa_utama == "de":
        komponen_ekspansi.append("musim 'de'")
    info_ekspansi = " + ".join(komponen_ekspansi)
    info_kp = (
        f" | impor_kp={len(data_kp)} entri" if data_kp is not None else ""
    )

    print(
        f"Memulai riset kata kunci: benih={', '.join(daftar_benih)} | "
        f"negara={args.negara} | bahasa={bahasa_aktif} | "
        f"rentang={args.rentang} | ekspansi={info_ekspansi} | "
        f"total kueri={len(daftar_kueri)}{info_kp}",
        file=sys.stderr,
    )

    semua_observasi, statistik = kumpulkan_saran(
        daftar_kueri,
        negara=args.negara,
        bahasa=bahasa_aktif,
        jeda_detik=JEDA_REQUEST_DETIK,
        timeout=TIMEOUT_REQUEST_DETIK,
    )
    hasil = agregasi_kata_kunci(semua_observasi, data_kp=data_kp)
    tautan_trends = buat_tautan_trends(
        [item.kata_kunci for item in hasil[:MAKS_KATA_TRENDS]],
        negara=args.negara,
        rentang=args.rentang,
    )

    print(format_tabel(hasil, maks_baris=args.maks))
    print()
    print(
        format_ringkasan(
            hasil,
            statistik=statistik,
            negara=args.negara,
            bahasa=bahasa_aktif,
            rentang=args.rentang,
            tautan_trends=tautan_trends,
            file_impor_kp=args.impor_kp,
            total_baris_kp=len(data_kp) if data_kp is not None else None,
        )
    )

    if args.out:
        try:
            jalur_csv = simpan_csv(hasil, args.out, tautan_trends=tautan_trends)
            catatan_parsial = " (parsial)" if statistik.terhenti_pengguna else ""
            print(
                f"\nHasil berhasil disimpan ke CSV{catatan_parsial}: {jalur_csv} "
                f"({len(hasil)} baris kata kunci unik).",
                file=sys.stderr,
            )
        except OSError as galat:
            print(
                f"\n[Galat] Gagal menyimpan CSV '{args.out}': {galat}",
                file=sys.stderr,
            )
            return 1

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\n[Info] Program dihentikan oleh pengguna (Ctrl+C).", file=sys.stderr)
        raise SystemExit(130)
