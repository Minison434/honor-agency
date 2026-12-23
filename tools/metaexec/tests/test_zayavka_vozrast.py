"""ТЗ раздел 4 — user_age_unknown в копии группы 2100.

Meta дописывает user_age_unknown в targeting группы; сверка снимает поле, _snapshot проверял сырую группу.
Правило ТЗ: снять с копии только верхний ключ targeting и только при значении False (до X.build и
unknown_fields); в POST поля нет. Любое другое значение (True, 0, None, вложенное, другое незнакомое поле)
— отказ, без POST. Замена копии от прошлой замены проходит.
Через публичные пути: run_once, Meta-фейк (поле в objs targeting), приёмка FakePaperclip.
"""
from datetime import timedelta

from tests.zayavka_base import ZarBase
from tests.test_executor import NOW, make_prop
from tests.test_replace import rep_action


def _post_has_field(posts, field="user_age_unknown"):
    return any(field in str(v) for (_m, _p, params) in posts for v in (params or {}).values())


class VozrastTests(ZarBase):
    def set_age_flag(self, value, key="user_age_unknown"):
        self.meta.objs["2100"]["targeting"][key] = value

    def run_once_r1(self):
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW))
        return self.posts()

    def test_false_passes_and_field_not_in_post(self):
        self.set_age_flag(False)
        posts = self.run_once_r1()
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertGreater(len(posts), 0, "user_age_unknown=false: замена не пошла: " + repr(self.sent_all()))
        self.assertFalse(_post_has_field(posts), "поле user_age_unknown ушло в POST")

    def _refused(self, value, label):
        self.set_age_flag(value)
        posts = self.run_once_r1()
        self.assertIsNone(self.exc, "{}: запуск упал: {!r}".format(label, self.exc))
        self.assertEqual(len(posts), 0, "{}: должен быть отказ без POST, POST={}".format(label, len(posts)))

    def test_true_is_refusal(self):
        self._refused(True, "True")

    def test_zero_is_refusal(self):
        self._refused(0, "0")

    def test_none_is_refusal(self):
        self._refused(None, "None")

    def test_nested_value_is_refusal(self):
        self._refused({"x": 1}, "вложенное")

    def test_other_unknown_field_is_refusal(self):
        self.meta.objs["2100"]["targeting"]["other_unknown"] = True
        posts = self.run_once_r1()
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertEqual(len(posts), 0, "другое незнакомое поле: должен быть отказ без POST")

    def test_copy_of_previous_replacement_passes(self):
        self.set_age_flag(False)
        self.put_r1(NOW)
        self.go(NOW, pc=self.pc(NOW))
        copies = self.copies()
        self.assertTrue(copies, "первая замена не создала копию: " + repr(self.sent_all()))
        # копия после замены r1 уже имеет возраст r1 (25–45): from заявки r2 — это её текущий возраст
        act = rep_action(oid=copies[0], to={"age_min": 30, "age_max": 40})
        act["fix"]["from"] = {"age_min": 25, "age_max": 45}
        prop, h2 = make_prop([act], pid="r2")
        self.put("r2.json", {"id": "r2", "kind": "replace", "proposal": prop}, mtime=NOW.timestamp())
        before = len(self.posts())
        # вторая замена группы — через >7 суток: правило «1 замена на группу за 7 дней» не ослабляем
        t2 = NOW + timedelta(days=8)
        self.go(t2, pc=self.pc(t2, pid="r2", h=h2))
        self.assertIsNone(self.exc, repr(self.exc))
        self.assertGreater(len(self.posts()) - before, 0, "замена копии от прошлой замены не прошла")
