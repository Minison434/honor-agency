// Пульт в лёгкой версии: те же вопросы, задачи и постановка задач, что в башне (pult.js), без сцены.
// Собирается в dist/pult-lite.js; сервер пульта подключает его к lite.html. Без сервера лёгкая версия прежняя.
import base from '../css/tower3d.css';
import own from '../css/pult.css';
import lite from '../css/pult-lite.css';
import { initPult } from './pult.js';

const style = document.createElement('style');
// из стилей башни берём только переменные цветов и шрифтов, остальное лёгкой версии не нужно
style.textContent = base.slice(base.indexOf(':root'), base.indexOf('}', base.indexOf(':root')) + 1) + own + lite;
document.head.append(style);
const app = document.createElement('div');
app.id = 'app';
app.innerHTML = '<div class="p-lite__top"><h1>Honor Agency</h1><a href="/?lite=0">Открыть башню</a></div><div class="hero"></div>';
document.body.append(app);
initPult({ apply: () => {}, say: () => {} }, { app, main: app.querySelector('.hero') });
