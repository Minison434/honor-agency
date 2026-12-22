# Paperclip (доска агентства)
Команда: `~/honor-bot/bin/pc`. Компания: C="$PAPERCLIP_COMPANY_ID" (переменная окружения, ID компании)
- Задачи: `pc issue list -C $C`; одна: `pc issue get AAA-1`; комментарии: `pc issue comments AAA-1`
- Новая: `pc issue create -C $C --standalone --status todo --title "…" --description "…" --assignee-agent-id ID`
- Комментировать и менять статус чужих задач тебе нельзя (403, правило Paperclip), не обходи. Нужны правки: новая задача «Правки к AAA-N» тому же агенту, в описании ссылка на AAA-N и список правок. Принять или закрыть: задача Тимлиду.
- Агенты и их ID: `pc agent list -C $C`
Приёмка у Тимлида. Завёл задачу: проверь через минуту, что она пошла в работу. Если агент в status error, прочитай ошибку последнего запуска: `pc run list -C $C --agent-id ID --limit 2`.
Голосовые владельца: `~/honor-bot/bin/slushat файл` даст текст. Написать владельцу первым: положи .txt в ~/honor-bot/outbox (сначала под именем .tmp, потом переименуй).
