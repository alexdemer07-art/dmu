// Счётчик прослушанного времени. Чистая логика без DOM — её гоняет node:test.
//
// Считаем не «сколько вкладка была открыта», а сколько звука реально доиграло.
// Ключевой приём: берём `min(Δ медиапозиции, Δ реального времени)`. Перемотка
// двигает медиапозицию на минуту за долю секунды — реальное время её обрежет,
// и в зачёт попадёт только то, что прошло на самом деле. А фоновая вкладка,
// которую браузер душит до одного `timeupdate` в минуту, не теряет время:
// оба Δ вырастут одинаково.
//
// Модуль ничего не знает о треках и сети: `send` приходит снаружи, поэтому
// сломанная сеть или выключенный API не могут сломать воспроизведение.

export const CHUNK_SECONDS = 30; // размер пакета, чтобы не дёргать сервер каждую секунду
export const MIN_SECONDS = 5; // меньше — не замер, а шум
// Порог засчитанного прослушивания для постоянной статистики: трек играл ≥30 с.
export const QUALIFY_SECONDS = 30;
const MAX_COUNTED = 86400; // сервер не примет больше суток за один замер

/**
 * @param {object} options
 * @param {(packet: {track_id: string|null, seconds: number, completed: boolean}) => void} options.send
 * @param {number} [options.chunkSeconds]
 * @param {number} [options.minSeconds]
 * @param {() => number} [options.now] — часы в миллисекундах, подменяются в тестах
 */
export function createMeter({
  send,
  chunkSeconds = CHUNK_SECONDS,
  minSeconds = MIN_SECONDS,
  now = () => Date.now(),
} = {}) {
  let trackId = null;
  let lastPos = null;
  let lastWall = null;
  let pending = 0;
  let completed = false;
  // Секунды всей сессии трека (не сбрасываются на паузе/пакете) и признак,
  // что qualified уже отправлен: сервер считает прослушивание ровно один раз.
  let sessionSeconds = 0;
  let qualifiedSent = false;

  function resetClock() {
    lastPos = null;
    lastWall = null;
  }

  function flush() {
    const whole = Math.floor(pending);
    if (!trackId || whole <= 0) return false;
    // Остаток меньше минимума не отправляем: сервер всё равно отбросит, а
    // запрос — это трафик и строка в журнале. При смене трека остаток просто
    // не переезжает на следующий.
    if (whole < minSeconds) {
      pending = 0;
      completed = false;
      return false;
    }
    const qualified = !qualifiedSent && sessionSeconds >= QUALIFY_SECONDS;
    const packet = {
      track_id: trackId,
      seconds: Math.min(whole, MAX_COUNTED),
      completed,
      qualified,
    };
    pending -= whole;
    completed = false;
    try {
      send(packet);
      if (qualified) qualifiedSent = true;
    } catch {
      // Сеть — не повод останавливать музыку. Потеря пакета дешевле тишины.
    }
    return true;
  }

  return {
    /** Старт воспроизведения: с этой позиции начинаем считать. */
    play(position = 0) {
      lastPos = Number(position) || 0;
      lastWall = now();
    },

    /** Тик плеера: `timeupdate` или ручной вызов. */
    tick(position = 0) {
      const pos = Number(position) || 0;
      const wall = now();
      if (lastPos === null || lastWall === null) {
        lastPos = pos;
        lastWall = wall;
        return;
      }
      const media = pos - lastPos;
      const real = (wall - lastWall) / 1000;
      lastPos = pos;
      lastWall = wall;
      if (!(media > 0) || !(real > 0)) return;
      const counted = Math.min(media, real);
      pending += counted;
      sessionSeconds += counted;
      if (pending >= chunkSeconds) flush();
    },

    /** Пауза, буферизация или уход со страницы: часы замирают. */
    pause() {
      resetClock();
    },

    /** Трек доиграл. `false` для превью: 30 секунд — не весь трек. */
    end(wasCompleted = true) {
      if (wasCompleted) completed = true;
      resetClock();
      flush();
    },

    /** Смена трека: остаток старого закрываем его же id. */
    switchTo(id) {
      flush();
      trackId = id ? String(id) : null;
      pending = 0;
      sessionSeconds = 0;
      qualifiedSent = false;
      completed = false;
      resetClock();
    },

    /**
     * Тот же трек, но теперь известен наш id в каталоге (`/api/play` вернул
     * `track_id`). Пакет не закрываем: это одно прослушивание, а не два.
     */
    retarget(id) {
      if (id) trackId = String(id);
    },

    /** Отправить остаток сейчас (пауза, уход со страницы). */
    flush() {
      return flush();
    },

    /** Для тестов и отладки: сколько накоплено и на каком треке. */
    state() {
      return { trackId, pending, completed, sessionSeconds, qualifiedSent };
    },
  };
}
