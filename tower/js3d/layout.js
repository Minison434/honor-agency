// Расстановка рабочих мест по этажу. Чистая функция без three.js: её же гоняют тесты.
// Два ряда по шесть мест: у окон и у задней стены, между ними проход. Место менеджера у лифта.
export const COLS = 6, MAX_PEOPLE = 11, FOOT = { u: 1.3, d: 1.2 }; // половины габарита места, м
// порядок занятия мест: сначала вразбежку по всей длине этажа, потом промежутки
const ORDER = [['f', 1], ['f', 4], ['b', 1], ['b', 5], ['f', 3], ['f', 0], ['b', 4], ['f', 5], ['b', 0], ['f', 2], ['b', 2]];

export function slots(W, D) {
  const pitch = (W - 2.2) / COLS, front = 1.6, back = D - 1.75;
  const at = (row, col) => {
    const u = 1.1 + pitch * (col + 0.5);
    return { row, col, u, d: row === 'f' ? front : back, face: u < W / 2 ? 1 : -1 };
  };
  return { manager: at('b', 3), list: ORDER.map(([r, c]) => at(r, c)), lift: { u: W / 2, d: D - 0.25 }, aisle: (front + back) / 2 };
}
// n человек, не считая менеджера. Возвращает места людей, место менеджера и несколько пустых столов.
export function layout(W, D, n) {
  const s = slots(W, D), k = Math.min(n, MAX_PEOPLE);
  return { manager: s.manager, people: s.list.slice(0, k), spare: s.list.slice(k, k + Math.max(0, 4 - k)), lift: s.lift, aisle: s.aisle };
}
// Путь от лифта к месту: дверь, проход, вдоль прохода, место.
export function pathTo(W, D, slot) {
  const s = slots(W, D);
  return [[s.lift.u, s.lift.d], [s.lift.u, s.aisle], [slot.u, s.aisle], [slot.u, slot.d]];
}
