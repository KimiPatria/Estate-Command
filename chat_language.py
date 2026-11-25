"""The language the chat replies in, decided once per message in code.

Policy (2026-11-20, evals/golden_chat_id.yaml):
  1. A message that is clearly in one language is answered in that language,
     so a user who switches mid-chat is followed.
  2. A message with no language of its own ("EB?", "chart", "Agustus 2026?",
     a clicked option such as "ripe bunches") keeps the language of the chat:
     the language of the previous reply.
  3. The first message of a chat with no language of its own follows the
     page language the user picked in the settings menu.

Why in code: asked to "reply in the language the user wrote in", Nova answered
short Indonesian questions with English data words ("Total panen tahun 2025")
in English, and every language-neutral follow-up in English; with the old
keyword lists (one per route) the routes also disagreed with each other.

The decision is request-scoped (a ContextVar, like chat_events): set it with
use() at the start of a message, read it anywhere with current(), name() or
pick(). Every prompt that writes user-visible text gets `line()`, and every
fixed reply goes through pick().
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

EN, ID = "en", "id"
NAMES = {EN: "English", ID: "Indonesian"}

# Words that say "this sentence is Indonesian": function words, question words,
# verbs of asking, and month names in their Indonesian spelling. Weight 1.
_ID_STRONG = set("""
yang dan di ke dari untuk dengan pada ini itu apa apakah berapa bagaimana gimana siapa mana kenapa mengapa
kapan dimana tolong mohon silakan tampilkan berikan buatkan buat bandingkan bandingkanlah lihat lihatkan
hitung jelaskan kalau kalo saja ada tidak bukan sudah belum bisa boleh kita kami saya aku kamu anda
bulan tahun minggu hari harian bulanan tahunan mingguan lalu depan kemarin terakhir sekarang semua seluruh setiap
tiap lainnya lain dibandingkan dibanding dimaksud artinya arti maksud maksudnya ya dong sih paling tertinggi
terendah terbanyak tersedikit banyak jumlah selama sepanjang sampai hingga antara sama halo hai terima
kasih tadi juga atau lagi masih apa-apa perkiraan ramalan proyeksi prediksi laporan grafik grafiknya
januari februari maret mei juni juli agustus oktober desember triwulan kuartal semester
""".split())
# Plantation words staff use in Indonesian. An English speaker may borrow one
# ("Total panen for Estate C"), so they count half: alone they do not outweigh
# the English words around them.
_ID_WEAK = set("""
janjang tandan panen dipanen kebun tonase pabrik mangkir pemanen blok divisi brondolan matang mentah busuk
karyawan absensi hadir cuti lembur pupuk pemupukan hektar luas produksi kinerja performa efisiensi mandor kerani
tenaga kerja upah biaya
""".split())
# English function and question words. Data terms ("ripe bunches", "yield",
# "estate", "block") are left out on purpose: Indonesian staff type them too.
_EN = set("""
the a an of in on for to with by from at and or is are was were be been do does did what which who whom how why
when where many much show me give compare than last next this that these those it its each every all other others
my our we you i can could would please top best worst highest lowest most least hello hi thanks thank about between
versus there their has have had any some only also not no same run tell list
""".split())
_TOKEN = re.compile(r"[a-zA-Z]+(?:-[a-zA-Z]+)?")


def score(text: str) -> tuple[float, float]:
    """(Indonesian, English) evidence in a message."""
    i = e = 0.0
    for w in _TOKEN.findall(text or ""):
        w = w.lower()
        if w in _ID_STRONG:
            i += 1
        elif w in _ID_WEAK:
            i += 0.5
        elif w in _EN:
            e += 1
        elif len(w) > 5 and w.endswith("nya"):        # grafiknya, perkiraannya, totalnya
            i += 1
    return i, e


def detect(text: str) -> Optional[str]:
    """'id' or 'en' when the message clearly has a language, else None."""
    i, e = score(text)
    if i >= 1 and i >= 2 * e:
        return ID
    if e >= 1 and e >= 2 * i:
        return EN
    return None


def _turn_lang(turn: dict) -> Optional[str]:
    meta = turn.get("meta") or {}
    if meta.get("lang") in NAMES:
        return meta["lang"]
    # Turns stored before the decision was recorded: read the question, then the answer.
    return detect(turn.get("question") or "") or detect(turn.get("answer") or "")


def decide(message: str, turns: list[dict] | None = None, page_lang: Optional[str] = None) -> str:
    """The reply language for `message`: its own, else the chat's, else the page's."""
    own = detect(message)
    if own:
        return own
    for t in reversed(turns or []):
        lang = _turn_lang(t)
        if lang:
            return lang
    return page_lang if page_lang in NAMES else EN


# ── request scope ──────────────────────────────────────────────────────────

_current: ContextVar[Optional[str]] = ContextVar("chat_reply_language", default=None)


@contextmanager
def use(lang: str):
    token = _current.set(lang if lang in NAMES else EN)
    try:
        yield
    finally:
        _current.reset(token)


def current(message: Optional[str] = None) -> str:
    """The decided language; outside a chat request, the message's own (else English)."""
    lang = _current.get()
    if lang:
        return lang
    return detect(message or "") or EN


def is_id(message: Optional[str] = None) -> bool:
    return current(message) == ID


def name(message: Optional[str] = None) -> str:
    """'Indonesian' | 'English', as prompts name it."""
    return NAMES[current(message)]


def line(message: Optional[str] = None) -> str:
    """The instruction every prompt that writes user-visible text ends with."""
    lang = name(message)
    return (f"REPLY LANGUAGE: {lang}. Write every sentence in {lang}, whatever language the data, "
            f"column names or earlier messages are in. Keep names, codes and figures exactly as given.")


def pick(en: str, id_: str, message: Optional[str] = None) -> str:
    """A fixed reply in the decided language."""
    return id_ if is_id(message) else en
