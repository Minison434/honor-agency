"""`python3 -m server proverka`: проверка на настоящем Paperclip теми же запросами, что шлёт башня.

Создаёт задачу «ТЕСТ, закрыть» в статусе backlog (агентов это не будит), проверяет на ней запросы пульта
и в конце всегда отменяет. Кроме неё ничего не трогает."""
import uuid

from . import actions, paperclip, state, store

TITLE = 'ТЕСТ, закрыть'
TEXT = 'Проверка пульта. Ничего делать не нужно.'


class Skip(Exception):
    pass


def run(cfg, out=print):
    client = paperclip.Client(cfg)
    st = state.State(client, cfg)
    act = actions.Actions(cfg, client, st)
    failed, made = [], []

    def step(point, name, fn):
        try:
            note = fn() or ''
            out('OK       %s %s%s' % (point, name, ': ' + note if note else ''))
            return True
        except Skip as e:
            out('ПРОПУСК  %s %s: %s' % (point, name, e))
            return False
        except actions.Fail as e:
            why = e.body['message']
        except (paperclip.Down, paperclip.Rejected) as e:
            why = str(e)
        except AssertionError as e:
            why = str(e)
        failed.append(point)
        out('СБОЙ     %s %s: %s' % (point, name, why))
        return False

    def need(ok, why):
        if not ok:
            raise AssertionError(why)

    def do(what, **body):
        return act.run(what, dict(body, key=str(uuid.uuid4())), 'proverka')

    def open_ask(kind):
        issue = act.own_issue(made[0])
        asks = state.asks_of(issue, client.interactions(made[0]), cfg, client.comments)
        ask = next((a for a in asks if a['type'] == kind), None)
        need(ask, 'созданный вопрос не виден пульту')
        return ask

    def interaction(kind, payload):
        res = client.add_interaction(made[0], {'kind': kind, 'continuationPolicy': 'none', 'payload': payload})
        need(state.sid(res.get('id')), 'вопрос не создался')

    def closed():
        need(not any(str(x.get('status')).lower() == 'pending' for x in client.interactions(made[0])),
             'после ответа вопрос всё ещё pending')

    def create():
        agents = [a for a in client.agents() if str(a.get('status')).lower() != 'terminated']
        lead = act.lead()
        person = next((state.sid(a['id']) for a in agents if state.sid(a['id']) != lead), lead)
        res = client.create(actions.issue_body(TITLE, TEXT, 'low', person, lead, None, status='backlog'))
        need(isinstance(res, dict) and state.sid(res.get('id')), 'в ответе нет id задачи')
        made.append(state.sid(res['id']))
        return 'этап проверки Тимлидом принят' if person != lead else 'других агентов нет, этап проверки не проверен'

    def company():
        issue = client.issue(made[0])
        need(issue.get('companyId') == cfg['company_id'], 'в задаче нет companyId или он чужой: пульт откажет на любое действие')
        row = next((i for i in client.issues() if state.sid(i.get('id')) == made[0]), None)
        need(row, 'задачи нет в списке компании')
        return 'описание в списке есть' if 'description' in row else 'в списке задач нет описания (пульт дочитает сам)'

    def unassign():
        # без исполнителя задачу можно открыть (todo): будить некого, а пульт показывает вопросы только открытых задач
        client.patch(made[0], {'assigneeAgentId': None})
        need(not client.issue(made[0]).get('assigneeAgentId'), 'исполнитель не снялся')
        client.patch(made[0], {'status': 'todo'})

    def files():
        data = 'проверка вложения'.encode('utf-8')
        up = act.stage('proverka.txt', data)
        do('comment', issue=made[0], text='Проверка: комментарий и вложение.', uploads=[up['upload']])
        got = [f for f in map(state.file_info, client.attachments(made[0])) if f]
        need(got, 'вложение не появилось в списке')
        need(client.download(got[0]['id']) == data, 'скачалось не то, что отправили')

    def comment():
        need(any('Проверка: комментарий' in str(c.get('body')) for c in client.comments(made[0])), 'комментарий не найден')

    def status():
        do('priority', issue=made[0], priority='high')
        need(str(client.issue(made[0]).get('priority')) == 'high', 'срочность не изменилась')

    def questions():
        interaction('ask_user_questions', {'version': 1, 'questions': [{'id': 'q1', 'prompt': 'Проверка пульта?', 'selectionMode': 'single',
                                                                       'required': True, 'options': [{'id': 'yes', 'label': 'Да'}, {'id': 'no', 'label': 'Нет'}]}]})
        ask = open_ask('questions')
        do('answer', issue=made[0], ask=ask['id'], version=ask['version'], answers=[{'questionId': 'q1', 'optionIds': ['yes']}])
        closed()

    def confirm():
        for decision in ('accept', 'reject'):
            interaction('request_confirmation', {'version': 1, 'prompt': 'Проверка пульта: ' + decision})
            ask = open_ask('confirm')
            do('answer', issue=made[0], ask=ask['id'], version=ask['version'], decision=decision, text='проверка')
            closed()
        return 'suggest_tasks и приёмка не проверяются: «да» по нему создаёт настоящие задачи'

    def back():
        client.patch(made[0], {'assigneeUserId': cfg['owner_user_id'], 'status': 'todo'})
        need(state.is_owner_task(client.issue(made[0]), cfg), 'задача не назначилась владельцу: проверьте owner_user_id')
        ask = open_ask('text')
        # как при ответе на дайджест, но возвращаем в backlog без исполнителя, чтобы никого не будить
        client.add_comment(made[0], 'Проверка: ответ на задачу-вопрос.')
        client.patch(made[0], {'assigneeAgentId': None, 'assigneeUserId': None, 'status': 'backlog'})
        issue = client.issue(made[0])
        need(not issue.get('assigneeUserId') and issue.get('status') == 'backlog', 'задача не вернулась от владельца')
        return ask['title']

    def wake():
        raise Skip('команда никого не будит. Вручную: поставьте из башни задачу «ответь одним словом», '
                   'напишите по ней комментарий и проверьте, что агент проснулся оба раза и после «Вернуть с замечанием»')

    def cancel():
        do('cancel', issue=made[0])
        need(client.issue(made[0]).get('status') == 'cancelled', 'задача не отменилась, отмените вручную')

    try:
        if step('[4]', 'новая задача с проверкой (backlog)', create):
            try:
                step('[6]', 'companyId в задаче', company)
                step('[4]', 'снять исполнителя', unassign)
                step('[5]', 'вложение: отправить, увидеть, скачать', files)
                step('[7]', 'комментарий', comment)
                step('[7]', 'статус и срочность', status)
                step('[1]', 'вопрос ask_user_questions и ответ', questions)
                step('[2]', 'подтверждение «да» и «нет»', confirm)
                step('[3]', 'задача на владельце: ответ и возврат', back)
                step('[7]', 'просыпается ли агент', wake)
            finally:
                step('[0]', 'отменить тестовую задачу «%s»' % TITLE, cancel)
    except Exception:
        if made:
            out('Тестовая задача %s могла остаться открытой: отмените вручную.' % made[0])
        raise
    out('Итог: всё прошло.' if not failed else 'Итог: сбои в пунктах %s.' % ', '.join(sorted(set(failed))))
    return 1 if failed else 0
