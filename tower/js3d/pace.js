// Ритм кадров: когда рисовать кадр, а когда пропустить. Без three.js и без страницы, чтобы проверять числами.

// Шаг кадров монитора по промежуткам между вызовами requestAnimationFrame. Берётся середина из 20 последних
// промежутков (редкий короткий или длинный промежуток и дрожание не сбивают) и держится наименьшее значение:
// медленная отрисовка шаг монитора не удлиняет. Вверх ползёт очень медленно, на случай смены экрана.
export function createPeriod() {
  let buf = [], value = 0;
  return {
    feed(gap) {
      if (!(gap > 3 && gap < 100)) return value;
      buf.push(gap);
      if (buf.length < 20) return value;
      const v = buf.sort((a, b) => a - b)[10]; buf = [];
      value = !value || v < value ? v : value + (v - value) * 0.01;
      return value;
    },
    get value() { return value; },
  };
}

const FAST = 5.2; // шаг экрана короче (быстрее 190 Гц): рисуем через кадр
export const LIVE_FPS = 50; // живая сцена должна давать не меньше; иначе ступень ниже
// Дольше какого среднего времени кадра живая сцена понижает ступень: 20 мс, на медленном экране шаг экрана с запасом.
export const liveLimit = (period) => Math.max(1000 / LIVE_FPS, (period || 16.7) * 1.25);

// Что делать в этот вызов requestAnimationFrame: 'draw' рисовать, 'skip' пропустить, 'still' вести чёткий кадр покоя.
//   since   мс с прошлого нарисованного кадра
//   period  шаг кадров монитора, мс (0: ещё не известен)
//   moving  идёт ввод, перелёт или переход
//   once    заказан разовый кадр
//   alive   на экране что-то движется само: люди на открытом этаже, ходьба, мигающие сигналы
//   focus   окно в фокусе
//   sharp   есть чёткий кадр покоя (ступень рисует мельче родного)
//   frozen  время сцены стоит (нижняя ступень на этаже, «меньше движения», ?static)
//   calm    «меньше движения» или ?static: редкие кадры
// Пока что-то движется, рисуется каждый кадр монитора: своего счёта времени нет, поэтому шаг ровный на 60, 75, 120
// и 144 Гц. Экран быстрее 190 Гц: через кадр. Окно не в фокусе: не чаще 30 раз в секунду.
export function plan({ since, period = 0, moving = false, once = false, alive = false, focus = true, sharp = false, frozen = false, calm = false }) {
  if (period && period < FAST && since < period * 1.5) return 'skip';
  if (moving || once) return 'draw';
  if (alive) return !focus && since < 28 ? 'skip' : 'draw';
  if (sharp) return 'still';
  if (frozen && !calm) return 'skip';
  return since < 1000 / (calm ? 1.4 : focus ? 12 : 4) - 2 ? 'skip' : 'draw';
}
