"""prosby: разбор chat.md, очистка, поиск просьб, markdown. Данные выдуманные."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from honor_bridge import prosby as P
from honor_bridge.common import KYIV

FIXTURE = """\
**2026-11-20 09:10** — Лана Тестова: дайте звіти, будь ласка
**2026-11-20 09:12** — Manager: дайте звіти
**2026-11-20 09:13** — AGENCYHEAD: дайте звіти
**2026-11-23 10:00** — Лана Тестова: треба меню на тиждень, важливо
**2026-11-23 10:01** — Manager: треба меню на тиждень, важливо
**2026-11-23 10:02** — AGENCYHEAD: треба меню на тиждень, важливо
это строка без шаблона
**2026-11-24 12:00** — Лана Тестова: [media: document 1_2.oga]
**2026-11-24 12:05** — Лана Тестова: (ответ на #3) когда будет готово? [media: photo 5_6.jpg] [пропущено >50МБ]
**2026-11-24 12:10** — Лана Тестова: ок, спасибо
"""

SINCE = datetime(2026, 11, 1, tzinfo=timezone.utc)


class ParseChatTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "chat.md")
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(FIXTURE)

    def tearDown(self):
        self._tmp.cleanup()

    def test_lines_and_tails(self):
        msgs = P.parse_chat(self.path)
        self.assertEqual(len(msgs), 9)  # строка без шаблона пропущена
        first = msgs[0]
        self.assertEqual(first["dt"], datetime(2026, 11, 20, 9, 10, tzinfo=timezone.utc))
        self.assertEqual(first["author"], "Лана Тестова")
        self.assertEqual(first["text"], "дайте звіти, будь ласка")
        self.assertFalse(first["voice"])

    def test_voice_and_reply_media_cut(self):
        msgs = P.parse_chat(self.path)
        voice = msgs[6]
        self.assertTrue(voice["voice"])
        self.assertEqual(voice["text"], "")
        reply = msgs[7]
        self.assertFalse(reply["voice"])
        self.assertEqual(reply["text"], "когда будет готово?")


class SanitizeTest(unittest.TestCase):
    def test_phone(self):
        self.assertEqual(P.sanitize("звоните +380 00 000-00-01 пожалуйста"),
                         "звоните [номер] пожалуйста")
        self.assertEqual(P.sanitize("(000) 000-00-01"), "[номер]")

    def test_email(self):
        self.assertEqual(P.sanitize("пишите sample.user@example.org"), "пишите [почта]")

    def test_url_cut_after_query_and_hash(self):
        self.assertEqual(P.sanitize("см. https://example.com/a?token=1#x там"),
                         "см. https://example.com/a там")

    def test_password_with_separator_cuts_rest(self):
        self.assertEqual(P.sanitize("пароль: Hunter22 и всё"), "пароль: [вырезано]")

    def test_password_without_separator_cuts_next_latin_token(self):
        self.assertEqual(P.sanitize("логин test_user"), "логин [вырезано]")

    def test_password_cyrillic_next_token_kept(self):
        self.assertEqual(P.sanitize("пароль від сайту"), "пароль від сайту")

    def test_dates_untouched(self):
        s = "срок 01.12.2026-21.12.2026 и 2026-12-21"
        self.assertEqual(P.sanitize(s), s)

    def test_secret_token(self):
        self.assertEqual(P.sanitize("ключ Xk9mQ2pL тут"), "ключ [вырезано] тут")
        self.assertEqual(P.sanitize("Pa$$w0rd!"), "[вырезано]")

    def test_long_latin_token(self):
        self.assertEqual(P.sanitize("abcdefghijklmnopqrstuvwxyz"), "[вырезано]")

    def test_exception_keep_words(self):
        old = set(P.KEEP_WORDS)
        try:
            P.KEEP_WORDS.clear()
            P.KEEP_WORDS.add("9primers")
            self.assertEqual(P.sanitize("проект 9Primers ок"), "проект 9Primers ок")
        finally:
            P.KEEP_WORDS.clear()
            P.KEEP_WORDS.update(old)

    def test_without_keep_word_cut(self):
        old = set(P.KEEP_WORDS)
        try:
            P.KEEP_WORDS.clear()
            self.assertEqual(P.sanitize("проект 9Primers ок"), "проект [вырезано] ок")
        finally:
            P.KEEP_WORDS.clear()
            P.KEEP_WORDS.update(old)

    def test_key_cuts_all_latin_tail(self):
        self.assertEqual(P.sanitize("пароль від кабінету qwerty12"), "пароль від кабінету [вырезано]")
        self.assertEqual(P.sanitize("мій пароль від пошти qwerty"), "мій пароль від пошти [вырезано]")
        self.assertEqual(P.sanitize("пасс: zzz111"), "пасс: [вырезано]")

    def test_key_forms_and_case(self):
        self.assertEqual(P.sanitize("паролі qwerty12"), "паролі [вырезано]")
        self.assertEqual(P.sanitize("пароля qwerty12"), "пароля [вырезано]")
        self.assertEqual(P.sanitize("PASSWORD abc123 і кирилиця"), "PASSWORD [вырезано] і кирилиця")
        self.assertEqual(P.sanitize("Токен zzz111 тут"), "Токен [вырезано] тут")

    def test_key_tail_keeps_marks_and_dates(self):
        self.assertEqual(P.sanitize("пароль qwerty [почта] 25.12.2026"),
                         "пароль [вырезано] [почта] 25.12.2026")
        self.assertEqual(P.sanitize("пароль від пошти qwerty, [почта] 25.12.2026"),
                         "пароль від пошти [вырезано], [почта] 25.12.2026")

    def test_no_key_latin_kept(self):
        self.assertEqual(P.sanitize("звіт qwerty12 готовий"), "звіт qwerty12 готовий")

    def test_underscore_campaign_name_kept(self):
        self.assertEqual(P.sanitize("кампания PRJ_Sample_EN_2027 готова"),
                         "кампания PRJ_Sample_EN_2027 готова")
        self.assertEqual(P.sanitize("PRJ-Sample-EN-2027"), "PRJ-Sample-EN-2027")

    def test_mixed_case_digit_with_dash_kept(self):
        self.assertEqual(P.sanitize("Xk9-mQ2pL"), "Xk9-mQ2pL")


class IsRequestTest(unittest.TestCase):
    def test_positive(self):
        for s in ("дайте звіти", "дай мне", "жду", "надо сделать", "как дела?", "ASAP пожалуйста"):
            self.assertTrue(P.is_request(s), s)

    def test_negative(self):
        for s in ("Николи не было", "ненадолго", "ждут", "всё хорошо"):
            self.assertFalse(P.is_request(s), s)


class FindRequestsAcceptanceTest(unittest.TestCase):
    """Приёмочный: выдуманный chat.md, клиент находится, свои и игнор — нет."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        path = os.path.join(self._tmp.name, "chat.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(FIXTURE)
        self.chats = {"Тестовый чат": P.parse_chat(path)}

    def tearDown(self):
        self._tmp.cleanup()

    def test_client_found_others_not(self):
        found = P.find_requests(self.chats, ["Manager"], ["AGENCYHEAD"], SINCE)
        authors = {r["author"] for r in found}
        self.assertEqual(authors, {"Лана Тестова"})
        texts = [r["text"] for r in found]
        self.assertIn("дайте звіти, будь ласка", texts)
        self.assertIn(
            "треба меню на тиждень, важливо",
            texts,
        )

    def test_voice_only_and_sorted_newest_first(self):
        found = P.find_requests(self.chats, ["Manager"], ["AGENCYHEAD"], SINCE)
        self.assertEqual(found[0]["dt"], datetime(2026, 11, 24, 12, 5, tzinfo=timezone.utc))
        voice = [r for r in found if r["voice_only"]]
        self.assertEqual(len(voice), 1)
        self.assertEqual(voice[0]["text"], "[голосовое, текста нет]")
        self.assertEqual(voice[0]["dt"], datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc))

    def test_since_filters(self):
        since = datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc)
        found = P.find_requests(self.chats, ["Manager"], ["AGENCYHEAD"], since)
        self.assertTrue(all(r["dt"] >= since for r in found))
        self.assertTrue(all(r["author"] == "Лана Тестова" for r in found))


class RenderTest(unittest.TestCase):
    def test_empty(self):
        out = P.render("Тест Клиент", [], 24, 7)
        self.assertIn("# Просьбы: Тест Клиент (за 24 ч, ждущие ответа за 7 дн., время Киев)", out)
        self.assertIn("Новых просьб не найдено.", out)

    def test_kyiv_time(self):
        dt = datetime(2026, 12, 21, 8, 16, tzinfo=timezone.utc)
        req = [{"dt": dt, "chat": "чат", "author": "Лана Тестова",
                "text": "дайте звіт", "voice_only": False}]
        out = P.render("Тест Клиент", req, 12, 7)
        self.assertIn("- 21.12 10:16 · чат · Лана Тестова: дайте звіт", out)
        self.assertEqual(dt.astimezone(KYIV).hour, 10)

    def _req(self, dt, chat, text, voice_only=False, **extra):
        r = {"dt": dt, "chat": chat, "author": "Лана Тестова", "text": text,
             "voice_only": voice_only}
        r.update(extra)
        return r

    def test_voice_only_grouped_per_chat(self):
        req = [
            self._req(datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc), "Чат А",
                      "[голосовое, текста нет]", voice_only=True),
            self._req(datetime(2026, 11, 24, 12, 5, tzinfo=timezone.utc), "Чат А",
                      "[голосовое, текста нет]", voice_only=True),
            self._req(datetime(2026, 11, 23, 9, 0, tzinfo=timezone.utc), "Чат Б",
                      "[голосовое, текста нет]", voice_only=True),
        ]
        out = P.render("Тест Клиент", req, 24, 7)
        self.assertIn("- Чат А: голосовых без текста: 2, последнее 24.11 14:05", out)
        self.assertIn("- Чат Б: голосовых без текста: 1, последнее 23.11 11:00", out)
        self.assertNotIn("[голосовое, текста нет]", out)
        self.assertNotIn("Новых просьб не найдено.", out)

    def test_voice_group_lines_after_text_lines(self):
        req = [
            self._req(datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc), "чат",
                      "[голосовое, текста нет]", voice_only=True),
            self._req(datetime(2026, 11, 24, 11, 0, tzinfo=timezone.utc), "чат", "дайте звіт"),
        ]
        out = P.render("Тест Клиент", req, 24, 7).splitlines()
        text_idx = next(i for i, ln in enumerate(out) if "дайте звіт" in ln)
        grp_idx = next(i for i, ln in enumerate(out) if "голосовых без текста" in ln)
        self.assertLess(text_idx, grp_idx)

    def test_unclear_tag_on_text_and_voice_chat(self):
        req = [
            self._req(datetime(2026, 11, 24, 11, 0, tzinfo=timezone.utc), "чат",
                      "дайте звіт", unclear=True),
            self._req(datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc), "общий",
                      "[голосовое, текста нет]", voice_only=True, unclear=True),
            self._req(datetime(2026, 11, 24, 12, 1, tzinfo=timezone.utc), "общий",
                      "[голосовое, текста нет]", voice_only=True),
        ]
        out = P.render("Тест Клиент", req, 24, 7)
        self.assertIn("· чат · Лана Тестова: дайте звіт [проект уточнить]", out)
        self.assertIn("- общий: голосовых без текста: 2, последнее 24.11 14:01 [проект уточнить]", out)

    def test_no_unclear_tag_without_flag(self):
        req = [self._req(datetime(2026, 11, 24, 11, 0, tzinfo=timezone.utc), "чат", "дайте звіт")]
        out = P.render("Тест Клиент", req, 24, 7)
        self.assertNotIn("проект уточнить", out)

    def test_only_voice_is_not_empty_list(self):
        req = [self._req(datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc), "чат",
                         "[голосовое, текста нет]", voice_only=True)]
        out = P.render("Тест Клиент", req, 24, 7)
        self.assertNotIn("Новых просьб не найдено.", out)


def _asr_fixture():
    """Выдуманный chat.md с голосовыми и папка расшифровок. Возвращает (tmpdir, chat_path, asr_dir)."""
    tmp = tempfile.TemporaryDirectory()
    root = tmp.name
    chat_dir = os.path.join(root, "Тестовый чат")
    asr_chat = os.path.join(root, "asr", "Тестовый чат")
    os.makedirs(chat_dir)
    os.makedirs(asr_chat)
    chat = os.path.join(chat_dir, "chat.md")
    asr = os.path.join(root, "asr")
    with open(chat, "w", encoding="utf-8") as fh:
        fh.write(
            "**2026-11-24 12:00** — Лана Тестова: [media: document 123456_123456.oga]\n"
            "**2026-11-24 12:01** — Лана Тестова: подпись [media: document 777_1.ogg]\n"
            "**2026-11-24 12:02** — Лана Тестова: [media: document 888_1.oga]\n"
            "**2026-11-24 12:03** — Лана Тестова: [media: document 999_1.oga]\n"
            "**2026-11-24 12:04** — Лана Тестова: [media: document 555_1.oga]\n"
        )
    with open(os.path.join(asr_chat, "123456.txt"), "w", encoding="utf-8") as fh:
        fh.write("[uk 11s] дайте звіти\nбудь ласка\n")
    with open(os.path.join(asr_chat, "777.txt"), "w", encoding="utf-8") as fh:
        fh.write("треба звіт")
    with open(os.path.join(asr_chat, "999.txt"), "w", encoding="utf-8") as fh:
        fh.write("  \n")
    with open(os.path.join(asr_chat, "555.txt"), "w", encoding="utf-8") as fh:
        fh.write("[ru 3s] ок, спасибо")
    return tmp, chat, asr


class AsrTest(unittest.TestCase):
    """Расшифровки: есть/нет файла, метка языка, пустая, ошибка чтения поднимается."""

    def setUp(self):
        self._tmp, self.chat, self.asr = _asr_fixture()

    def tearDown(self):
        self._tmp.cleanup()

    def test_transcription_read_label_cut_newlines_to_space(self):
        msgs = P.parse_chat(self.chat, asr_dir=self.asr)
        self.assertEqual(msgs[0]["text"], "дайте звіти будь ласка")
        self.assertTrue(msgs[0]["transcribed"])
        self.assertTrue(msgs[0]["voice"])
        self.assertNotIn("[uk", msgs[0]["text"])

    def test_transcription_after_caption(self):
        msgs = P.parse_chat(self.chat, asr_dir=self.asr)
        self.assertEqual(msgs[1]["text"], "подпись треба звіт")
        self.assertTrue(msgs[1]["transcribed"])

    def test_missing_file_is_not_error(self):
        msgs = P.parse_chat(self.chat, asr_dir=self.asr)
        self.assertEqual(msgs[2]["text"], "")
        self.assertFalse(msgs[2]["transcribed"])
        self.assertTrue(msgs[2]["voice"])

    def test_empty_transcription_is_no_transcription(self):
        msgs = P.parse_chat(self.chat, asr_dir=self.asr)
        self.assertEqual(msgs[3]["text"], "")
        self.assertFalse(msgs[3]["transcribed"])

    def test_no_asr_dir_keeps_old_behaviour(self):
        msgs = P.parse_chat(self.chat)
        self.assertTrue(all(m["transcribed"] is False for m in msgs))
        self.assertEqual(msgs[0]["text"], "")
        self.assertTrue(msgs[0]["voice"])

    def test_explicit_chat_name(self):
        msgs = P.parse_chat(self.chat, asr_dir=self.asr, chat_name="Тестовый чат")
        self.assertTrue(msgs[0]["transcribed"])
        msgs = P.parse_chat(self.chat, asr_dir=self.asr, chat_name="другой чат")
        self.assertFalse(msgs[0]["transcribed"])

    def test_permission_error_is_raised(self):
        real_open = open

        def fake_open(path, *a, **kw):
            if str(path).endswith(".txt"):
                raise PermissionError("нет доступа")
            return real_open(path, *a, **kw)

        with mock.patch("builtins.open", side_effect=fake_open):
            with self.assertRaises(PermissionError):
                P.parse_chat(self.chat, asr_dir=self.asr)


class TranscribedRequestsTest(unittest.TestCase):
    """Расшифрованные голосовые: просьба — с префиксом; не просьба — нет; без текста — свёртка."""

    def setUp(self):
        self._tmp, chat, asr = _asr_fixture()
        self.chats = {"Тестовый чат": P.parse_chat(chat, asr_dir=asr)}

    def tearDown(self):
        self._tmp.cleanup()

    def test_transcribed_request_marked(self):
        found = P.find_requests(self.chats, [], [], SINCE)
        by_min = {r["dt"].minute: r for r in found if not r["voice_only"]}
        self.assertEqual(by_min[0]["text"], "(голосовое) дайте звіти будь ласка")
        self.assertTrue(by_min[0]["voice"])
        self.assertEqual(by_min[1]["text"], "(голосовое) подпись треба звіт")
        self.assertTrue(by_min[1]["voice"])

    def test_transcribed_non_request_excluded(self):
        found = P.find_requests(self.chats, [], [], SINCE)
        self.assertFalse(any(r["dt"].minute == 4 for r in found))

    def test_voice_only_fields(self):
        found = P.find_requests(self.chats, [], [], SINCE)
        voice = [r for r in found if r["voice_only"]]
        self.assertEqual(sorted(r["dt"].minute for r in voice), [2, 3])
        self.assertTrue(all(r["voice"] for r in voice))
        self.assertTrue(all(r["text"] == "[голосовое, текста нет]" for r in voice))


class StatusTest(unittest.TestCase):
    """Статусы ответов: выдуманный chat.md и messages.jsonl."""

    MD = (
        "**2026-11-20 10:00** — Лана Тестова: дайте звіти\n"
        "**2026-11-20 11:00** — Manager: готово (ответ на #1)\n"
        "**2026-11-21 09:00** — Лана Тестова: нужен отчёт\n"
        "**2026-11-21 09:00** — Manager: принял\n"
        "**2026-11-22 12:00** — Лана Тестова: пришлите цифры\n"
        "**2026-11-22 13:00** — неизвестно: пришлите ещё\n"
        "**2026-11-22 13:30** — Чужой Ник: ок (ответ на #5)\n"
    )
    DATES = ["2026-11-20T10:00:00+00:00", "2026-11-20T11:00:00+00:00",
             "2026-11-21T09:00:00+00:00", "2026-11-21T09:00:00+00:00",
             "2026-11-22T12:00:00+00:00", "2026-11-22T13:00:00+00:00",
             "2026-11-22T13:30:00+00:00"]
    NOW = datetime(2026, 11, 22, 15, 30, tzinfo=timezone.utc)

    def _chat(self, dates=DATES, jsonl=True):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = os.path.join(tmp.name, "chat.md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.MD)
        if jsonl:
            with open(os.path.join(tmp.name, "messages.jsonl"), "w", encoding="utf-8") as fh:
                for i, d in enumerate(dates, 1):
                    fh.write(json.dumps({"id": i, "date": d}) + "\n")
        return path

    def _found(self, path):
        chats = {"чат": P.parse_chat(path)}
        return {r["text"]: r for r in P.find_requests(chats, ["Manager"], [], SINCE, now=self.NOW)}

    def test_parse_reply_to_and_ids_from_jsonl(self):
        msgs = P.parse_chat(self._chat())
        self.assertEqual([m["idx"] for m in msgs], list(range(7)))
        self.assertEqual([m["id"] for m in msgs], list(range(1, 8)))
        self.assertEqual(msgs[1]["reply_to"], 1)
        self.assertIsNone(msgs[0]["reply_to"])

    def test_answered_by_reply_to(self):
        r = self._found(self._chat())["дайте звіти"]
        self.assertEqual(r["status"], "answered")
        self.assertEqual(r["status_at"], datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc))
        self.assertEqual(P.status_text(r), "ответили 20.11 13:00")

    def test_after_same_minute_line_below(self):
        r = self._found(self._chat())["нужен отчёт"]
        self.assertEqual(r["status"], "after")
        self.assertEqual(P.status_text(r), "наши писали после: 21.11 11:00")

    def test_after_without_jsonl(self):
        msgs = P.parse_chat(self._chat(jsonl=False))
        self.assertTrue(all(m["id"] is None for m in msgs))
        self.assertEqual(self._found(self._chat(jsonl=False))["дайте звіти"]["status"], "after")

    def test_waiting_hours_unknown_author_and_foreign_reply(self):
        found = self._found(self._chat())
        r = found["пришлите цифры"]
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["wait_hours"], 3)
        self.assertEqual(P.status_text(r), "ЖДЁТ ОТВЕТА 3 ч")
        r2 = found["пришлите ещё"]
        self.assertEqual(r2["status"], "waiting")
        self.assertEqual(r2["wait_hours"], 2)

    def test_jsonl_mismatch_gives_no_ids(self):
        dates = list(self.DATES)
        dates[4] = "2026-11-22T12:01:00+00:00"
        msgs = P.parse_chat(self._chat(dates=dates))
        self.assertTrue(all(m["id"] is None for m in msgs))
        self.assertEqual(self._found(self._chat(dates=dates))["дайте звіти"]["status"], "after")

    def test_jsonl_count_mismatch_gives_no_ids(self):
        msgs = P.parse_chat(self._chat(dates=self.DATES[:6]))
        self.assertTrue(all(m["id"] is None for m in msgs))

    def test_broken_jsonl_gives_no_ids(self):
        path = self._chat()
        with open(os.path.join(os.path.dirname(path), "messages.jsonl"), "w", encoding="utf-8") as fh:
            fh.write("{не json\n" * 7)
        self.assertTrue(all(m["id"] is None for m in P.parse_chat(path)))

    def test_jsonl_permission_error_is_raised(self):
        path = self._chat()
        real_open = open

        def fake_open(p, *a, **kw):
            if str(p).endswith("messages.jsonl"):
                raise PermissionError("нет доступа")
            return real_open(p, *a, **kw)

        with mock.patch("builtins.open", side_effect=fake_open):
            with self.assertRaises(PermissionError):
                P.parse_chat(path)

    def test_render_suffix(self):
        found = list(self._found(self._chat()).values())
        out = P.render("Тест", found, 48, 7)
        self.assertIn("· Лана Тестова: дайте звіти — ответили 20.11 13:00", out)
        self.assertIn("· Лана Тестова: пришлите цифры — ЖДЁТ ОТВЕТА 3 ч", out)

    def test_status_text_empty_without_status(self):
        self.assertEqual(P.status_text({"dt": self.NOW}), "")


class WaitWindowTest(unittest.TestCase):
    """Окно ждущих (waiting_since) против окна since. Выдуманные сообщения, границы включительно."""

    NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    SINCE = NOW - timedelta(hours=48)
    WSINCE = NOW - timedelta(days=7)

    def _msg(self, ago, text="дайте звіти", author="Lana", mid=None, reply_to=None, voice=False):
        m = {"dt": self.NOW - ago, "author": author, "text": text, "voice": voice,
             "transcribed": False, "id": mid}
        if reply_to is not None:
            m["reply_to"] = reply_to
        return m

    def _find(self, msgs, waiting=True):
        chats = {"чат": msgs}
        return P.find_requests(chats, ["Manager"], [], self.SINCE, now=self.NOW,
                               waiting_since=self.WSINCE if waiting else None)

    def test_waiting_exactly_seven_days_taken(self):
        self.assertEqual(len(self._find([self._msg(timedelta(days=7))])), 1)

    def test_waiting_seven_days_plus_minute_not_taken(self):
        self.assertEqual(self._find([self._msg(timedelta(days=7, minutes=1))]), [])

    def test_waiting_beyond_48h_taken_only_with_window(self):
        m = [self._msg(timedelta(hours=48, minutes=1))]
        self.assertEqual(len(self._find(m)), 1)
        self.assertEqual(self._find(m, waiting=False), [])

    def test_waiting_voice_only_by_window(self):
        m = [self._msg(timedelta(days=6), text="", voice=True)]
        found = self._find(m)
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["voice_only"])
        self.assertEqual(self._find(m, waiting=False), [])

    def test_answered_exactly_48h_taken(self):
        msgs = [self._msg(timedelta(hours=48), mid=5),
                self._msg(timedelta(hours=1), text="готово", author="Manager", reply_to=5)]
        found = self._find(msgs)
        self.assertEqual([r["status"] for r in found], ["answered"])

    def test_answered_48h_plus_minute_not_taken(self):
        msgs = [self._msg(timedelta(hours=48, minutes=1), mid=5),
                self._msg(timedelta(hours=1), text="готово", author="Manager", reply_to=5)]
        self.assertEqual(self._find(msgs), [])

    def test_after_exactly_48h_taken_and_48h_plus_minute_not(self):
        at = [self._msg(timedelta(hours=48)), self._msg(timedelta(hours=1), text="ок", author="Manager")]
        self.assertEqual([r["status"] for r in self._find(at)], ["after"])
        past = [self._msg(timedelta(hours=48, minutes=1)),
                self._msg(timedelta(hours=1), text="ок", author="Manager")]
        self.assertEqual(self._find(past), [])

    def test_no_window_keeps_old_behaviour(self):
        self.assertEqual(P.find_requests({"чат": [self._msg(timedelta(days=3))]}, ["Manager"], [],
                                         self.SINCE, now=self.NOW), [])

    def test_render_header_with_days(self):
        out = P.render("Тест", [], 48, 7).splitlines()
        self.assertEqual(out[0], "# Просьбы: Тест (за 48 ч, ждущие ответа за 7 дн., время Киев)")


if __name__ == "__main__":
    unittest.main()


class HasAskTest(unittest.TestCase):
    """has_ask: выдуманные фразы. Ложь — пустая болтовня; истина — любой признак просьбы."""

    FALSE = [
        "каву я вимкнула",
        "Давайте до 17:00 почекаємо. А якщо не вийде, я тоді скажу, яка кава краще.",
        "Поки ще чекаю відповідь від колеги, але можливо не встигнемо сьогодні з меню.",
        "зараз ще одну суміш перевіримо",
        "Ну да, согласна. Я хотела кофе с кардамоном сделать, ахахаха",
    ]
    TRUE = [
        "дайте звіти",
        "Приберіть цукор у каві, будь ласка",
        "Скажешь, всё ли ок, чтобы кафе открыли",
        "И вот тут добавить про доставку, а то не понятно, что заказать",
        "Можем сделать новые крео?",
        "скиньте до 25",
        "коли буде звіт",
    ]

    def test_false_phrases(self):
        for t in self.FALSE:
            with self.subTest(text=t):
                self.assertFalse(P.has_ask(t))

    def test_true_phrases(self):
        for t in self.TRUE:
            with self.subTest(text=t):
                self.assertTrue(P.has_ask(t))

    def test_question_in_url_not_counted(self):
        self.assertFalse(P.has_ask("глянь https://example.com/page?x=1 ок"))

    def test_whole_words_only(self):
        self.assertFalse(P.has_ask("дайтеся туди"))
        self.assertTrue(P.has_ask("ДАЙТЕ цифры"))


class BucketTest(unittest.TestCase):
    """find_requests: bucket main | aside | noask. Выдуманные сообщения."""

    NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    SINCE = NOW - timedelta(hours=48)
    WSINCE = NOW - timedelta(days=7)
    NICKS = ["AGENCYHEAD"]
    WORDS = ["реклам", "звіт"]

    def _msg(self, ago, text, author="Lana", mid=None, reply_to=None, voice=False, transcribed=False):
        m = {"dt": self.NOW - ago, "author": author, "text": text, "voice": voice,
             "transcribed": transcribed, "id": mid, "idx": 0}
        if reply_to is not None:
            m["reply_to"] = reply_to
        return m

    def _find(self, msgs, chat="school_smm", mention=("school_smm",)):
        return P.find_requests({chat: msgs}, ["Manager"], [], self.SINCE, now=self.NOW,
                               waiting_since=self.WSINCE, mention_chat_names=mention,
                               our_nicks=self.NICKS, work_words=self.WORDS)

    def test_aside_by_no_address_in_mention_chat(self):
        found = self._find([self._msg(timedelta(hours=2), "дайте цифры")])
        self.assertEqual(found[0]["bucket"], "aside")

    def test_addressed_by_nick_is_main(self):
        found = self._find([self._msg(timedelta(hours=2), "@AGENCYHEAD дайте цифры", mid=5)])
        self.assertEqual(found[0]["bucket"], "main")

    def test_nick_needs_word_end(self):
        found = self._find([self._msg(timedelta(hours=2), "@AGENCYHEADOV дайте цифры", mid=5)])
        self.assertEqual(found[0]["bucket"], "aside")

    def test_addressed_by_reply_to_our_message(self):
        ours = {"dt": self.NOW - timedelta(hours=3), "author": "Manager", "text": "ок",
                "voice": False, "transcribed": False, "id": 77, "idx": 0}
        req = self._msg(timedelta(hours=2), "дайте звіти", mid=5, reply_to=77)
        found = self._find([ours, req])
        self.assertEqual(found[0]["bucket"], "main")

    def test_reply_to_other_message_is_aside(self):
        req = self._msg(timedelta(hours=2), "дайте цифры", mid=5, reply_to=99)
        self.assertEqual(self._find([req])[0]["bucket"], "aside")

    def test_work_word_addresses_us(self):
        found = self._find([self._msg(timedelta(hours=2), "дайте РЕКЛАМНЫЕ цифры")])
        self.assertEqual(found[0]["bucket"], "main")

    def test_transcribed_voice_work_word_addresses_us(self):
        m = self._msg(timedelta(hours=2), "дайте по рекламе", voice=True, transcribed=True)
        found = self._find([m])
        self.assertEqual(found[0]["bucket"], "main")

    def test_voice_only_in_mention_chat_is_aside_unless_reply(self):
        plain = self._msg(timedelta(hours=2), "", voice=True)
        self.assertEqual(self._find([plain])[0]["bucket"], "aside")
        ours = {"dt": self.NOW - timedelta(hours=3), "author": "Manager", "text": "ок",
                "voice": False, "transcribed": False, "id": 77, "idx": 0}
        reply = self._msg(timedelta(hours=2), "", voice=True, reply_to=77)
        self.assertEqual(self._find([ours, reply])[0]["bucket"], "main")

    def test_aside_ignores_status(self):
        ours = {"dt": self.NOW - timedelta(hours=1), "author": "Manager", "text": "ок",
                "voice": False, "transcribed": False, "id": 77, "idx": 0}
        req = self._msg(timedelta(hours=5), "дайте цифры", mid=5)
        found = self._find([req, ours])
        self.assertEqual(found[0]["status"], "after")
        self.assertEqual(found[0]["bucket"], "aside")

    def test_other_chat_not_filtered(self):
        found = self._find([self._msg(timedelta(hours=2), "дайте звіти")], chat="Звіти", mention=("school_smm",))
        self.assertEqual(found[0]["bucket"], "main")

    def test_waiting_without_ask_is_noask(self):
        found = self._find([self._msg(timedelta(hours=2), "Поки ще чекаю каву", mid=5)], chat="Звіти",
                           mention=())
        self.assertEqual(found[0]["status"], "waiting")
        self.assertEqual(found[0]["bucket"], "noask")

    def test_waiting_with_ask_is_main(self):
        found = self._find([self._msg(timedelta(hours=2), "дайте звіти", mid=5)], chat="Звіти", mention=())
        self.assertEqual(found[0]["bucket"], "main")

    def test_answered_without_ask_stays_main(self):
        ours = {"dt": self.NOW - timedelta(hours=1), "author": "Manager", "text": "ок",
                "voice": False, "transcribed": False, "id": 77, "idx": 0}
        req = self._msg(timedelta(hours=5), "Поки ще чекаю каву", mid=5)
        found = P.find_requests({"Звіти": [req, ours]}, ["Manager"], [], self.SINCE, now=self.NOW,
                                waiting_since=self.WSINCE, mention_chat_names=())
        self.assertEqual(found[0]["status"], "after")
        self.assertEqual(found[0]["bucket"], "main")


class RenderBucketTest(unittest.TestCase):
    def _r(self, text, bucket=None, status="waiting", chat="Звіти"):
        r = {"dt": datetime(2026, 12, 21, 8, 16, tzinfo=timezone.utc), "chat": chat,
             "author": "Лана Тестова", "text": text, "voice_only": False,
             "status": status, "status_at": None, "wait_hours": 5, "idx": 0}
        if bucket is not None:
            r["bucket"] = bucket
        return r

    def test_sections_without_status(self):
        out = P.render("Тест", [self._r("дайте звіти", "main"),
                                self._r("Розмова про фото", "aside", status="after"),
                                self._r("Поки чекаю", "noask")], 24, 7)
        self.assertIn("- 21.12 10:16 · Звіти · Лана Тестова: дайте звіти — ЖДЁТ ОТВЕТА 5 ч", out)
        self.assertIn("## Переписка без обращения к нам\n- 21.12 10:16 · Звіти · Лана Тестова: Розмова про фото\n", out)
        self.assertIn("## Не похоже на просьбу (ответа не ждём)\n- 21.12 10:16 · Звіти · Лана Тестова: Поки чекаю\n", out)
        self.assertNotIn("ЖДЁТ", out.split("## Переписка")[1])
        self.assertNotIn("Новых просьб не найдено.", out)

    def test_empty_when_all_empty(self):
        out = P.render("Тест", [], 24, 7)
        self.assertIn("Новых просьб не найдено.", out)
        self.assertNotIn("##", out)

    def test_no_key_bucket_is_main(self):
        out = P.render("Тест", [self._r("дайте звіти")], 24, 7)
        self.assertIn("ЖДЁТ ОТВЕТА", out)
        self.assertNotIn("##", out)
