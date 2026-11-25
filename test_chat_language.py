"""The chat's reply language (chat_language.py) and the Indonesian fixes that
came with it (2026-11-20, evals/golden_chat_id.yaml). No model calls."""
import pytest

import chat_language as L
from chat_charts import wants_chart
from chat_conversation import period_in_english
from chat_intent import asks_meaning


# ── the message's own language ─────────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "Total panen tahun 2025",                                        # short, English-looking first word
    "Total janjang matang per hektar",                               # plantation words only
    "total ripe bunches per estate di bulan September 2026 berapa?", # Indonesian around English data terms
    "laporan tonase harian ke pabrik",
    "kalau EB?",
    "buatkan grafiknya",
    "Agustus 2026?",                                                 # Indonesian month spelling
    "yang mana paling tinggi?",
    "halo, kamu bisa bantu apa saja??",
])
def test_indonesian_messages(message):
    assert L.detect(message) == L.ID


@pytest.mark.parametrize("message", [
    "Total harvest in 2025",
    "which one is the highest?",
    "Total panen for Estate C in October 2026",      # one borrowed Indonesian word
    "How many mangkir per estate in October 2026?",
    "hello, what can you do??",
    "run it",
])
def test_english_messages(message):
    assert L.detect(message) == L.EN


@pytest.mark.parametrize("message", ["EB?", "chart", "ripe bunches", "September 2025?", "ok", "2025"])
def test_messages_with_no_language(message):
    assert L.detect(message) is None


# ── the fallback chain ─────────────────────────────────────────────────────

def _turn(question, lang=None):
    return {"question": question, "answer": "", "meta": {"lang": lang} if lang else {}}


def test_clear_message_wins_over_the_chat():
    assert L.decide("which one is the highest?", [_turn("x", "id")]) == L.EN
    assert L.decide("yang mana paling tinggi?", [_turn("x", "en")]) == L.ID


def test_no_language_keeps_the_previous_reply_language():
    assert L.decide("EB?", [_turn("Ramalan produksi Estate C", "id")]) == L.ID
    assert L.decide("chart", [_turn("Total harvest", "en")], page_lang="id") == L.EN


def test_turns_stored_before_the_decision_are_read_from_their_question():
    assert L.decide("Agustus?", []) == L.ID
    assert L.decide("EB?", [_turn("Total janjang matang per kebun pada September 2026")]) == L.ID


def test_first_message_with_no_language_follows_the_page():
    assert L.decide("EB?", [], page_lang="id") == L.ID
    assert L.decide("EB?", [], page_lang="en") == L.EN
    assert L.decide("EB?", [], page_lang=None) == L.EN


def test_request_scope_names_and_picks():
    with L.use(L.ID):
        assert L.name() == "Indonesian"
        assert L.pick("Hello", "Halo") == "Halo"
        assert L.line().startswith("REPLY LANGUAGE: Indonesian")
    assert L.current("Total harvest in 2025") == L.EN       # outside a request: the message's own


def test_add_turn_records_the_language(tmp_path, monkeypatch):
    import chat_history
    import query_history
    monkeypatch.setattr(query_history, "_DB_PATH", tmp_path / "chat.db")
    monkeypatch.setattr(query_history, "_schema_ready", False)
    chat_history.init_chat_db()
    sid = chat_history.ensure_session(None, "q")
    with L.use(L.ID):
        chat_history.add_turn(sid, "Total panen", "Total panen ...", meta={"database": "live"})
    turn = chat_history.get_turns(sid)[-1]
    assert turn["meta"]["lang"] == L.ID


# ── the Indonesian-only bugs ───────────────────────────────────────────────

@pytest.mark.parametrize("message", ["apa yang dimaksud dengan ripeness rate?", "brondolan itu apa ya?",
                                     "arti dari brondolan", "what does ripeness rate mean?"])
def test_definition_questions_are_not_taken_for_data(message):
    assert asks_meaning(message)


@pytest.mark.parametrize("message", ["berapa total janjang tahun 2025?", "Total panen tahun 2025"])
def test_figure_questions_are_not_definitions(message):
    assert not asks_meaning(message)


@pytest.mark.parametrize("message", ["buatkan grafiknya", "chartnya", "tampilkan grafik", "chart that"])
def test_chart_requests(message):
    assert wants_chart(message)


@pytest.mark.parametrize("message,english", [
    ("Berapa orang yang mangkir per kebun di bulan Oktober 2026?", ["October 2026"]),
    ("Total janjang yang dipanen pada triwulan pertama 2025", ["Q1 2025 (the quarter)"]),
    ("panen per divisi bulan lalu", ["last month"]),
    ("Total panen 30 hari terakhir", ["the last 30 days"]),
    ("Total harvest in October 2026", []),
])
def test_indonesian_periods_spelled_out(message, english):
    assert period_in_english(message) == english
