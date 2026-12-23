# Модели людей

Все модели людей взяты из двух наборов Quaternius и распространяются по CC0 1.0 (общественное достояние):
можно использовать, менять и продавать без указания автора. Mixamo, Ready Player Me и Sketchfab не использовались.

| Набор | Автор | Страница набора | Лицензия | Скачано |
|---|---|---|---|---|
| Ultimate Modular Men Pack | Quaternius | https://quaternius.com/packs/ultimatemodularcharacters.html | CC0 1.0, https://creativecommons.org/publicdomain/zero/1.0/ | 23.12.2026 |
| Ultimate Modular Women Pack | Quaternius | https://quaternius.com/packs/ultimatemodularwomen.html | CC0 1.0, https://creativecommons.org/publicdomain/zero/1.0/ | 23.12.2026 |

Лицензия проверена дважды: на странице набора (строка License: CC0 со ссылкой на Creative Commons) и в файле `License.txt`
из папки набора на Google Drive автора (ссылка «Download» на странице набора). Копии этих файлов лежат рядом:
`vendor/models/LICENSE-Quaternius-men.txt` и `vendor/models/LICENSE-Quaternius-women.txt`
(в женском наборе автор оставил заголовок мужского; текст лицензии тот же, CC0).

## Какие файлы взяты

Папка `Individual Characters/glTF` каждого набора. В репо исходных файлов нет: из них собран один набор
`vendor/models/people.pack.json` (сборщик `tools/pack-people.mjs`). Начало SHA-256 исходников:

| Файл | Что взято | SHA-256 (начало) |
|---|---|---|
| men/Suit.gltf | голова, корпус, ноги, обувь; клипы Walk и Idle_Neutral; скелет | 6c89fbb31b96c1a6 |
| men/Casual_2.gltf | голова, корпус, ноги, обувь | 55c654d09a2a5ff6 |
| men/Casual_Hoodie.gltf | голова, корпус | dd74886c26998a0f |
| men/Adventurer.gltf | голова, корпус, ноги, обувь (без рюкзака) | 21f7a61afb6bd6ce |
| men/King.gltf | голова (без короны) | 659c7d84dcea8c63 |
| men/Beach.gltf | голова (без серёг) | 76e001ea131fd76a |
| women/Suit.gltf | голова, корпус, ноги, обувь; клипы Walk и Idle_Neutral; скелет | 937d5c8d08fb5570 |
| women/Casual.gltf | корпус, ноги, обувь | b0fe6e92219cd718 |
| women/Formal.gltf | голова, корпус, ноги, обувь | fdfcf454c4de037d |
| women/SciFi.gltf | голова | 86bcb11a1bc18c74 |
| women/Soldier.gltf | голова | 37112e60af92ff84 |
| women/Adventurer.gltf | голова | 65094211e53b49f6 |

Оружие (Pistol, Sword) и остальные персонажи наборов не взяты.

## Проверка скачанного

Файлы считались недоверенными: лежали в отдельной папке вне репо, запускать их не нужно, это JSON со встроенными
буферами. Сборщик читает только JSON и буферы `data:application/octet-stream;base64`, а файл с внешними ссылками,
картинками, расширениями glTF или с буфером не той длины отклоняет. В этих файлах ничего такого нет.

## Что сделано с моделями

- Части разных персонажей собираются в одного человека (общий скелет внутри набора), одежда, волосы и кожа перекрашены под роль.
- Вершины сшиты и записаны по 16 бит, веса костей по 8 бит, клипы пересчитаны на 24 кадра в секунду.
- На странице исходная гранёная сетка сглаживается (`js3d/subdiv.js`): гладкие нормали и один шаг подразделения Лупа.
- Позы (сидит, печатает, ждёт и другие) заданы кодом (`js3d/interior.js`, `js3d/people.js`); из набора взяты стойка и шаг.

## Что не взято и почему

Более новые наборы Quaternius (Universal Base Characters, Universal Animation Library, тоже CC0) раздаются только
через itch.io. Страница скачивания закрыта проверкой Cloudflare от автоматических запросов, обходить её не стали.
Если скачать их вручную, людей можно заменить: формат набора и сборщик останутся те же.

Мебель и вещи (монитор, клавиатура, кресло, растения, кружка, лампа, бумаги, рамы) сделаны кодом в `js3d/props.js`,
картинки на экранах и бумаге нарисованы кодом. Чужих файлов там нет.
