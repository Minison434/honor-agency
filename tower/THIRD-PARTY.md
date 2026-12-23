# Чужое в башне / Third-party material

Code of the tower itself is under the repository license ([../LICENSE](../LICENSE)). The items below keep their own licenses.
Код самой башни идёт под лицензией репозитория ([../LICENSE](../LICENSE)). Перечисленное ниже остаётся под своими лицензиями.

| What / Что | Author / Автор | License / Лицензия | License text / Текст | Changes / Что изменено |
|---|---|---|---|---|
| three.js 0.188, `vendor/three/` (https://github.com/mrdoob/three.js) | three.js authors, Copyright 2010-2026 | MIT | [vendor/three/LICENSE](vendor/three/LICENSE) | Only the needed files of the distribution are included. / Взяты только нужные файлы дистрибутива. |
| Golos Text, `fonts/golos-text-*.woff2` (https://github.com/googlefonts/golos-text) | The Golos Text Project Authors, Copyright 2019 | SIL OFL 1.1 | [fonts/LICENSE-GolosText.txt](fonts/LICENSE-GolosText.txt) | Latin and Cyrillic subsets in woff2; family name unchanged. / Наборы латиницы и кириллицы в woff2; имя шрифта не изменено. |
| PT Serif, `fonts/PT_Serif-Web-*.ttf` (https://github.com/google/fonts/tree/main/ofl/ptserif) | ParaType Ltd., Copyright 2010. Reserved Font Names "PT Sans", "PT Serif", "ParaType" | SIL OFL 1.1 | [fonts/LICENSE-PTSerif.txt](fonts/LICENSE-PTSerif.txt) | Original files, unmodified / Оригинальные файлы, без изменений |
| People models: Ultimate Modular Men Pack, `vendor/models/people.pack.json` (https://quaternius.com/packs/ultimatemodularcharacters.html) | Quaternius | CC0 1.0 | [vendor/models/LICENSE-Quaternius-men.txt](vendor/models/LICENSE-Quaternius-men.txt) | Parts combined, recolored, packed. Details: [vendor/MODELS.md](vendor/MODELS.md). / Части собраны, перекрашены, упакованы. |
| People models: Ultimate Modular Women Pack, same file (https://quaternius.com/packs/ultimatemodularwomen.html) | Quaternius | CC0 1.0 | [vendor/models/LICENSE-Quaternius-women.txt](vendor/models/LICENSE-Quaternius-women.txt) | Same. / То же. |

SHA-256 of the PT Serif files / PT Serif, контрольные суммы:

```
038ba7336bd7ea14f12ad155bed51a4345cac5153275d521dec3ba04021c526e  fonts/PT_Serif-Web-Bold.ttf
f57e95ff9dc85691a3b2e193f2028db36f6663939a46c0fc4f286d618b80b7ce  fonts/PT_Serif-Web-Italic.ttf
a4951fade06ff8f09b7673aa81ffb65a8cd409e24d3289a6dc670bc4dda2557a  fonts/PT_Serif-Web-Regular.ttf
```

The built page `dist/honor-tower-3d.html` embeds three.js, the fonts and the models. If you pass it on, pass these license texts with it.
Собранная страница `dist/honor-tower-3d.html` содержит three.js, шрифты и модели внутри. Передаёте её дальше: приложите эти тексты лицензий.

The "HA" mark (`img/ha-avatar.svg`) is the agency's own drawing. It is not third-party material.
Знак «HA» (`img/ha-avatar.svg`) нарисован для агентства, это не чужой материал.
