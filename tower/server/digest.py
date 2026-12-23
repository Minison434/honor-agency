"""Разбор задачи-дайджеста: разделы «## 1. Заголовок: да / нет». Не разобралось: None, текст показывается целиком."""
import re

_HEAD = re.compile(r'^##\s+(\d{1,2})[.)]\s*(.+?)\s*$')
_OTHER = re.compile(r'^#{1,2}\s+')
_YESNO = re.compile(r'[\s:—–\-,(\[«"*]*\bда\s*/\s*нет\b[\s)\]»"*.?]*$', re.IGNORECASE)


def parse(text):
    """-> {'intro': str, 'items': [{'n', 'title', 'body', 'yesno'}], 'outro': str} или None."""
    if not isinstance(text, str):
        return None
    intro, outro, items = [], [], []
    cur, fence, after = None, False, False
    for line in text.replace('\r\n', '\n').split('\n'):
        if line.lstrip().startswith('```'):
            fence = not fence
        m = None if fence else _HEAD.match(line)
        if m:
            if after:
                return None  # пункт после постороннего раздела: структура не та, не гадаем
            title, yesno = m.group(2), False
            cut = _YESNO.search(title)
            if cut and cut.start() > 0:
                title, yesno = title[:cut.start()], True
            cur = {'n': int(m.group(1)), 'title': title.strip(' *'), 'body': [], 'yesno': yesno}
            items.append(cur)
            continue
        if cur is not None and not fence and _OTHER.match(line):
            after, cur = True, None
        if cur is not None:
            cur['body'].append(line)
        elif after:
            outro.append(line)
        else:
            intro.append(line)
    nums = [i['n'] for i in items]
    if not any(i['yesno'] for i in items) or len(set(nums)) != len(nums):
        return None
    for i in items:
        i['body'] = '\n'.join(i['body']).strip()
    return {'intro': '\n'.join(intro).strip(), 'items': items, 'outro': '\n'.join(outro).strip()}


def compose(items, answers):
    """answers: {номер: {'choice': 'yes'|'no'|'own', 'text': str}} -> «1 да, 2 нет: …»."""
    parts = []
    for i in items:
        a = answers.get(i['n'])
        if not a:
            continue
        word = {'yes': ' да', 'no': ' нет', 'own': ''}[a['choice']]
        text = a.get('text', '').strip()
        parts.append('%d%s%s' % (i['n'], word, ': ' + text if text else ''))
    return ', '.join(parts)
