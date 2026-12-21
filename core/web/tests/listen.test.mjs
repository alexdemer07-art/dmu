// Счётчик прослушанного времени: перемотка не накручивает минуты, пауза не
// считается, остаток уезжает при смене трека. Запуск: node --test core/web/tests
import assert from 'node:assert/strict';
import test from 'node:test';

import { createMeter } from '../listen.mjs';

/** Счётчик с поддельными часами: тесты не зависят от реального времени. */
function harness(options = {}) {
  let clock = 0;
  const sent = [];
  const meter = createMeter({
    send: (packet) => sent.push(packet),
    now: () => clock,
    ...options,
  });
  return {
    meter,
    sent,
    /** Прокрутить реальное время на `ms` и отдать новую медиапозицию. */
    at(ms, position) {
      clock += ms;
      meter.tick(position);
    },
    play(position) {
      meter.play(position);
    },
  };
}

test('обычное прослушивание копится и уезжает пакетом на 30 секунд', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);

  // Секунда медиа за секунду реального времени — 35 секунд подряд.
  for (let second = 1; second <= 35; second += 1) h.at(1000, second);

  assert.equal(h.sent.length, 1, 'один пакет, а не 35 запросов');
  assert.deepEqual(h.sent[0], {
    track_id: 'tr_1',
    seconds: 30,
    completed: false,
    qualified: true,
  });
  assert.equal(h.meter.state().pending.toFixed(0), '5', 'остаток остался в накопителе');
});

test('qualified выставляется один раз на трек после тридцати секунд', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  for (let second = 1; second <= 75; second += 1) h.at(1000, second);

  assert.equal(h.sent.length, 2);
  assert.equal(h.sent[0].qualified, true);
  assert.equal(h.sent[1].qualified, false);
});

test('скип до тридцати секунд не засчитывается и сброс идёт на новом треке', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  for (let second = 1; second <= 20; second += 1) h.at(1000, second);
  h.meter.switchTo('tr_2');
  assert.equal(h.sent.length, 1);
  assert.equal(h.sent[0].qualified, false);

  h.play(0);
  for (let second = 1; second <= 35; second += 1) h.at(1000, second);
  assert.equal(h.sent[1].track_id, 'tr_2');
  assert.equal(h.sent[1].qualified, true);
});

test('перемотка вперёд не накручивает минуты', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  h.at(1000, 1);

  // Прыжок на 90 секунд, но в реальности прошла половина секунды.
  h.at(500, 91);

  assert.equal(h.sent.length, 0);
  assert.ok(h.meter.state().pending < 2, 'в зачёт попал только кусок реального времени');
});

test('пауза замораживает счётчик, а не досчитывает насквозь', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  h.at(1000, 1);

  h.meter.pause();
  // На паузе позиция не меняется, но даже если прилетел старый тик — не считаем.
  h.at(60_000, 1);

  assert.equal(h.sent.length, 0);
  assert.ok(h.meter.state().pending < 2);
});

test('конец трека отправляет остаток и помечает завершение', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  h.at(1000, 1);
  h.at(1000, 2);
  h.at(1000, 3);
  h.at(1000, 4);
  h.at(1000, 5);

  h.meter.end(true);

  assert.deepEqual(h.sent, [
    { track_id: 'tr_1', seconds: 5, completed: true, qualified: false },
  ]);
  assert.equal(h.meter.state().pending, 0);
});

test('превью кончилось — это не полный трек: completed остаётся false', () => {
  const h = harness();
  h.meter.switchTo('10');
  h.play(0);
  for (let second = 1; second <= 30; second += 1) h.at(1000, second);

  h.meter.end(false);

  const last = h.sent.at(-1);
  assert.equal(last.seconds, 30);
  assert.equal(last.completed, false);
});

test('остаток меньше пяти секунд не отправляется', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  h.at(1000, 1);
  h.at(1000, 2);
  h.at(1000, 3);

  h.meter.switchTo('tr_2');

  assert.equal(h.sent.length, 0, 'три секунды — шум, а не замер');
  assert.equal(h.meter.state().trackId, 'tr_2');
  assert.equal(h.meter.state().pending, 0);
});

test('смена трека закрывает остаток старым id и начинает новый счёт', () => {
  const h = harness();
  h.meter.switchTo('tr_1');
  h.play(0);
  for (let second = 1; second <= 8; second += 1) h.at(1000, second);

  h.meter.switchTo('tr_2');
  assert.deepEqual(h.sent, [
    { track_id: 'tr_1', seconds: 8, completed: false, qualified: false },
  ]);

  h.play(0);
  for (let second = 1; second <= 6; second += 1) h.at(1000, second);
  h.meter.end(true);

  assert.equal(h.sent.at(-1).track_id, 'tr_2');
});

test('retarget переводит накопленное на id из каталога, не дробя замер', () => {
  const h = harness();
  h.meter.switchTo('10'); // id Deezer из поиска
  h.play(0);
  for (let second = 1; second <= 7; second += 1) h.at(1000, second);

  h.meter.retarget('tr_10');
  h.meter.end(true);

  assert.equal(h.sent.length, 1);
  assert.equal(h.sent[0].track_id, 'tr_10');
  assert.equal(h.sent[0].seconds, 7);
});

test('упавшая отправка не ломает счётчик и не вылетает наружу', () => {
  let clock = 0;
  const meter = createMeter({
    send: () => {
      throw new Error('нет сети');
    },
    now: () => clock,
  });
  meter.switchTo('tr_1');
  meter.play(0);
  for (let second = 1; second <= 40; second += 1) {
    clock += 1000;
    assert.doesNotThrow(() => meter.tick(second));
  }
  assert.equal(meter.state().pending.toFixed(0), '10', 'счёт продолжается после потери пакета');
});
