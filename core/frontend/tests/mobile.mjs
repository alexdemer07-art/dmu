import { checkAdmin } from "./admin.mjs";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { webkit, chromium } from "playwright";
import assert from "node:assert/strict";
const engine = process.argv[2] === "webkit" ? webkit : chromium;
const browser = await engine.launch();
const page = await browser.newPage({
  viewport: { width: 390, height: 844 },
  isMobile: true,
  hasTouch: true,
});
const errors = [];
page.on("pageerror", (e) => {
  errors.push(e.message);
  console.error(e);
});
page.setDefaultTimeout(6000);
const url = "http://localhost:8877/";
const server = spawn(process.env.PYTHON || "python", ["tests/server.py"], {
  stdio: "inherit",
});
async function stop() {
  if (server.exitCode !== null || server.signalCode) return;
  const ended = once(server, "exit");
  server.kill("SIGINT");
  await ended;
}
const shot = async (label) => {
  if (process.env.DMU_SHOTS)
    await page.screenshot({ path: process.env.DMU_SHOTS + label + ".png" });
};
const btn = (name) => page.getByRole("button", { name, exact: true }).first();
const fit = async () =>
  assert.equal(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll("main,dialog[open]")].every(
          (e) => e.scrollWidth <= e.clientWidth + 1,
        ),
    ),
    true,
  );
// Keep the request pending until the loading state has actually been rendered.
async function whileLoading(trigger, selector, shotName) {
  await fetch(url + "test/hold", { method: "POST" });
  try {
    await trigger();
    const dance = page.locator(selector + " .ghost-dance");
    await dance.waitFor();
    await dance.evaluate((el) =>
      Promise.all([...el.querySelectorAll("img")].map((img) => img.decode())),
    );
    await shot(shotName);
  } finally {
    await fetch(url + "test/resume", { method: "POST" });
  }
}
try {
  for (let n = 0; n < 100; n++) {
    if (server.exitCode !== null) throw Error("Test server failed");
    if (
      await fetch(url + "healthz")
        .then((r) => r.ok)
        .catch(() => false)
    )
      break;
    await delay(50);
  }
  // Hold the profile check to inspect the splash without slowing down the app.
  const { promise: held, resolve: failProfile } = Promise.withResolvers();
  await page.route(
    "**/api/me",
    async (route) => {
      await held;
      await route.abort();
    },
    { times: 1 },
  );
  await page.goto(url);
  await page
    .locator(".splash .ghost-welcome img")
    .evaluate((img) => img.decode());
  await shot("ghost-start");
  failProfile();
  await page.locator(".splash .ghost-offline").waitFor();
  await page.waitForLoadState("networkidle");
  await shot("ghost-sad");
  await btn("Нет связи. Повторить").click();
  await btn("Войти").waitFor();
  await page.evaluate(() => document.fonts.ready);
  await shot("login");
  await fit();
  for (const [width, height] of [
    [1440, 900],
    [844, 390],
    [375, 667],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await fit();
    await shot("login" + width);
  }
  await btn("Установить").click();
  await btn("Закрыть").click();
  await page.locator("[name=username]").fill("listener");
  await page.locator("[name=password]").fill("listen-test");
  await btn("Войти").click();
  await page.getByRole("heading", { name: "Моя волна" }).waitFor();
  await btn("Слушать волну").waitFor();
  assert.deepEqual(await page.locator("nav button:visible").allTextContents(), [
    "Волна",
    "Обзор",
    "Поиск",
    "Подкасты",
    "Библиотека",
  ]);
  assert.equal(await page.locator("nav [aria-current]").textContent(), "Волна");
  assert.ok(await page.locator("audio").evaluate((a) => a.paused));
  await shot("start-wave");
  await btn("Обзор").click();
  await page.getByRole("heading", { name: "Обзор", exact: true }).waitFor();
  await page.locator(".tile").first().waitFor();
  await shot("home");
  await fit();
  await btn("Библиотека").click();
  await page.locator(".libraryWelcome .ghost").waitFor();
  await shot("ghost-hello");
  await btn("Найти музыку").click();
  await page.getByRole("searchbox").fill("Студия");
  await page.locator(".ghostStatus").waitFor();
  await page.getByRole("searchbox").clear();
  await page.locator(".ghostStatus").waitFor({ state: "detached" });
  await btn("Волна").click();
  await btn("Слушать волну").waitFor();
  assert.equal(await page.locator("main .row,.mini").count(), 0);
  await whileLoading(
    () => btn("Обновить волну").click(),
    ".ghostStatus",
    "ghost-wave",
  );
  await btn("Слушать волну").waitFor();
  await shot("wave-idle");
  await btn("Для работы").click();
  const cover = page.locator(".waveAlbum");
  await page.locator(".wavePortrait").evaluate((img) => img.decode());
  await cover.evaluate((img) => img.decode());
  await cover.tap();
  const full = page.getByRole("dialog", { name: "Сейчас играет" });
  await full.getByText("Запись 1").waitFor();
  await full.locator(".playing > img.cover").evaluate((img) => img.decode());
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  await shot("from-wave");
  await full.getByRole("button", { name: "Пауза" }).click();
  await btn("Закрыть").click();
  await cover.tap();
  await full.getByRole("button", { name: "Воспроизвести" }).waitFor();
  assert.ok(await page.locator("audio").evaluate((a) => a.paused));
  await btn("Закрыть").click();
  await btn("Для вас").click();
  await btn("Слушать волну").click();
  const playingTime = () =>
    page.locator("audio").evaluate((a) => a.currentTime);
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  assert.equal(await page.locator("main .row,.mini,dialog").count(), 0);
  for (const [width, height] of [
    [1440, 900],
    [844, 390],
    [375, 667],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await fit();
    await shot("wave-page" + width);
    assert.ok(
      await page
        .locator("main")
        .evaluate((m) => m.scrollHeight <= m.clientHeight + 1),
    );
  }
  await btn("Пауза").click();
  await btn("Воспроизвести").click();
  await btn("Следующий").click();
  await page.locator(".waveTitle").getByText("Запись 2").waitFor();
  await btn("Открыть плеер").click();
  await page.locator("dialog").getByText("Запись 2").waitFor();
  await btn("Закрыть").click();
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.15,
  );
  const started = await playingTime();
  for (const tab of ["Обзор", "Библиотека", "Поиск", "Подкасты"]) {
    await btn(tab).click();
    await page.locator(".mini").getByText("Запись 2").waitFor();
  }
  await btn("Волна").click();
  await page.locator(".waveTitle").getByText("Запись 2").waitFor();
  assert.ok((await playingTime()) > started);
  assert.equal(await page.locator(".mini").count(), 0);
  await btn("Для работы").click();
  await page.locator(".wavePortrait").evaluate((img) => img.decode());
  await page.locator(".waveAlbum").evaluate((img) => img.decode());
  await page.waitForFunction(
    () =>
      document.querySelector("audio").currentTime > 0.2 &&
      !document.querySelector(".wavePlay .spin"),
  );
  await fit();
  await shot("wave-work");
  const insets = await page.addStyleTag({
    content: ":root{--top:47px;--bottom:34px}",
  });
  await fit();
  await shot("wave-safe");
  assert.ok(
    await page
      .locator("main")
      .evaluate((m) => m.scrollHeight <= m.clientHeight + 1),
  );
  await insets.evaluate((el) => el.remove());
  await btn("Блюз").click();
  await page.locator(".waveArt .ghost").waitFor();
  await btn("Поиск").click();
  await btn("Волна").click();
  await page.waitForFunction(() => {
    const station = document.querySelector(".stations [aria-pressed=true]");
    return (
      station?.textContent === "Блюз" &&
      station.getBoundingClientRect().right <= innerWidth
    );
  });
  await btn("Обзор").click();
  await page.locator(".tile button").first().click();
  await btn("Пауза").waitFor();
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  const songStart = await playingTime();
  await btn("Волна").click();
  await btn("Слушать волну").waitFor();
  assert.equal(await page.locator(".mini").count(), 0);
  await btn("Обзор").click();
  await page.locator(".mini").getByText("Запись 1").waitFor();
  assert.ok((await playingTime()) > songStart);
  for (const [width, height] of [
    [1440, 900],
    [834, 1194],
    [844, 390],
    [375, 667],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await fit();
    await shot("app" + width);
    if (width <= 850) {
      const bounds = await page.locator("main").evaluate((main) => {
        const mini = document.querySelector(".mini").getBoundingClientRect();
        const nav = document.querySelector("nav").getBoundingClientRect();
        main.scrollTop = main.scrollHeight;
        const last = main.lastElementChild.getBoundingClientRect();
        main.scrollTop = 0;
        return {
          overlaps: main.getBoundingClientRect().bottom >= mini.bottom,
          aboveNav: mini.bottom <= nav.top,
          lastVisible: last.bottom <= mini.top,
        };
      });
      assert.deepEqual(bounds, {
        overlaps: true,
        aboveNav: true,
        lastVisible: true,
      });
    }
  }
  await page.locator(".mini .item").click();
  await fit();
  const pose = page.locator(".playing > .cover .ghostFrames");
  await page.locator(".playing > .cover .ghost-dance").waitFor();
  assert.equal(await pose.locator("img").count(), 4);
  await pose.evaluate((el) =>
    Promise.all([...el.children].map((img) => img.decode())),
  );
  assert.equal(
    await pose.evaluate((el) => getComputedStyle(el).animationDuration),
    "0.68s",
  );
  await shot("player");
  for (let i = 0; i < 4; i++) {
    const visible = await pose.evaluate((strip, index) => {
      const animation = strip.getAnimations()[0];
      animation.pause();
      animation.currentTime = (index + 0.5) * 170;
      const frame = strip.children[index].getBoundingClientRect();
      return (
        Math.abs(
          frame.left - strip.parentElement.getBoundingClientRect().left,
        ) < 1
      );
    }, i);
    assert.ok(visible, "Frame " + (i + 1) + " should be visible");
    await shot("ghost-frame" + i);
  }
  await page.emulateMedia({ reducedMotion: "reduce" });
  assert.equal(
    await pose.evaluate((el) => getComputedStyle(el).animationName),
    "none",
  );
  await page.emulateMedia({ reducedMotion: "no-preference" });
  await page.locator("dialog").getByRole("button", { name: "Пауза" }).click();
  await page.locator(".playing > .cover .ghost-rest").waitFor();
  await page
    .locator("dialog")
    .getByRole("button", { name: "Воспроизвести" })
    .click();
  await page.locator(".mini .ghost-dance").waitFor();
  const card = page.locator(".playerCard");
  await card.getByText("Запись 2", { exact: false }).waitFor();
  assert.equal(await card.locator(".cardSwitch").count(), 0);
  await card.getByText("Далее").click();
  await page.locator(".backPlayer").click();
  await btn("Текст").click();
  await page.locator("dialog input[type=file]").setInputFiles({
    name: "example.lrc",
    mimeType: "text/plain",
    buffer: Buffer.from("[00:00.00]Первая строка\n[00:15.00]Вторая строка"),
  });
  await page.locator("dialog").getByText("Первая строка").waitFor();
  await page.locator(".backPlayer").click();
  for (const [width, height] of [
    [1440, 900],
    [844, 390],
    [375, 667],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await fit();
    await shot("player" + width);
    assert.ok(
      await card.evaluate(
        (el) =>
          el.getBoundingClientRect().bottom <=
          el.closest("dialog").getBoundingClientRect().bottom + 1,
      ),
    );
  }
  await page
    .addStyleTag({ content: ":root{--top:47px;--bottom:34px}" })
    .then(async (tag) => {
      await shot("playerSafe");
      assert.ok(
        await card.evaluate(
          (el) => el.getBoundingClientRect().bottom <= innerHeight - 34,
        ),
      );
      await tag.evaluate((el) => el.remove());
    });
  const pages = card.locator(".cardPages");
  if (engine === chromium) {
    const client = await page.context().newCDPSession(page);
    const { x, y, width } = await pages.boundingBox();
    for (let i = 0; i <= 8; i++) {
      await client.send("Input.dispatchTouchEvent", {
        type: i ? "touchMove" : "touchStart",
        touchPoints: [{ x: x + width * (0.84 - i * 0.09), y: y + 30 }],
      });
    }
    await client.send("Input.dispatchTouchEvent", {
      type: "touchEnd",
      touchPoints: [],
    });
    await client.detach();
  } else {
    await pages.evaluate((el) => el.scrollBy({ left: el.clientWidth }));
  }
  await page.waitForFunction(() => {
    const el = document.querySelector(".cardPages");
    return el.scrollLeft >= el.clientWidth - 1;
  });
  await page.locator(".playing > .row").getByText("Запись 1").waitFor();
  await shot("lyrics");
  await page.evaluate(() => (document.querySelector("audio").currentTime = 16));
  await card.locator("strong").getByText("Вторая строка").waitFor();
  await btn("Открыть текст песни").click();
  await page.locator("dialog").getByText("Вторая строка").waitFor();
  await page.locator(".backPlayer").click();
  await btn("Повтор").click();
  await btn("Повтор").click();
  await card.getByText("На повторе").waitFor();
  await btn("Повтор").click();
  await page
    .locator("dialog")
    .getByRole("button", { name: "Следующий" })
    .click();
  await page.locator(".playing > .row").getByText("Запись 2").waitFor();
  assert.equal(await card.locator(".cardSwitch").count(), 0);
  await page
    .locator("dialog")
    .getByRole("button", { name: "Очередь", exact: true })
    .click();
  await page.locator("dialog .row").last().getByLabel("Выше").click();
  await btn("Закрыть").click();
  await btn("Поиск").click();
  await whileLoading(
    () => page.getByRole("searchbox").fill("Студия"),
    ".ghostStatus",
    "ghost-search",
  );
  await page.locator(".row .item").first().waitFor();
  const first = page.locator(".row").first();
  if (await first.getByLabel("Убрать из любимых").count()) {
    await Promise.all([
      page.waitForResponse("**/api/reaction"),
      first.getByLabel("Убрать из любимых").click(),
    ]);
  }
  await first.getByLabel("В любимые", { exact: true }).click();
  await btn("Библиотека").click();
  await page.getByRole("button", { name: /Загрузки 1/ }).waitFor();
  assert.equal(await page.locator(".libraryWelcome").count(), 0);
  await page.getByRole("button", { name: /Загрузки 1/ }).click();
  await page.locator(".row .item").first().click();
  await page.waitForFunction(() =>
    document.querySelector("audio").src.startsWith("blob:"),
  );
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  await page.waitForFunction(() => navigator.serviceWorker.controller !== null);
  if (engine === chromium) {
    await page.context().setOffline(true);
    await page.reload();
    await page.locator(".row .item").first().click();
    await page.waitForFunction(
      () => document.querySelector("audio").currentTime > 0.1,
    );
    await page.context().setOffline(false);
  }
  if (engine === webkit) {
    await page.context().setOffline(true);
    await page.locator(".row .item").first().click();
    await page.locator(".row .item").first().click();
    await page.waitForFunction(
      () =>
        document.querySelector("audio").currentTime > 0.2 &&
        !document.querySelector("audio").paused,
    );
    await page.context().setOffline(false);
  }
  await btn("Подкасты").click();
  await page.locator(".row .item").getByText("Выпуск 1").click();
  await page.locator(".mini .item").click();
  await page.waitForFunction(
    () =>
      document.querySelector("audio").currentTime > 0 &&
      document.querySelector("audio").src.includes("/podcasts/"),
  );
  const speed = card.getByLabel("Скорость воспроизведения");
  await speed.selectOption("1.5");
  await page.waitForFunction(
    () => document.querySelector("audio").playbackRate === 1.5,
  );
  assert.match(await card.locator("strong").innerText(), /^0:(20|19|18)$/);
  await page.locator(".toast").waitFor({ state: "hidden" });
  await page.locator(".playing > img.cover").evaluate((img) => img.decode());
  assert.equal(await page.locator(".playing > .cover .ghost").count(), 0);
  await shot("podcast");
  await btn("Закрыть").click();
  await btn("Волна").click();
  await btn("Слушать волну").waitFor();
  assert.equal(await page.locator(".mini").count(), 0);
  assert.ok(
    await page
      .locator("audio")
      .evaluate((a) => a.src.includes("/podcasts/") && !a.paused),
  );
  await btn("Обзор").click();
  await page.locator(".mini").getByText("Выпуск 1").waitFor();
  await whileLoading(() => btn("Слушать").click(), ".hero", "ghost-home");
  await page.locator(".hero .ghost-dance").waitFor({ state: "detached" });
  await page.locator(".mini .item").click();
  await page.locator("dialog").getByText("Запись 1").waitFor();
  await card.getByText("Моя волна").waitFor();
  await page.waitForFunction(
    () =>
      document.querySelector("audio").currentTime > 0.3 &&
      !document.querySelector(".playing .spin"),
  );
  assert.equal(
    await page.locator("audio").evaluate((el) => el.playbackRate),
    1,
  );
  await shot("wave");
  await page.locator("dialog").getByRole("button", { name: "Пауза" }).click();
  await page.waitForFunction(
    () =>
      document.querySelector(".waveBars i").style.animationPlayState ===
      "paused",
  );
  await page
    .locator("dialog")
    .getByRole("button", { name: "Воспроизвести" })
    .click();
  await btn("Настроить рекомендации").click();
  const [pref] = await Promise.all([
    page.waitForResponse("**/api/artist-pref"),
    btn("Чаще").click(),
  ]);
  assert.equal((await pref.json()).mode, "more");
  await page.locator(".backPlayer").click();
  await btn("Настройки звука").click();
  await page.getByLabel("DJ-режим «Волны»").check();
  await page.locator("dialog .backPlayer").click();
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  await page.evaluate(() => (document.querySelector("audio").currentTime = 23));
  await page.locator(".playing > .row").getByText("Запись 2").waitFor();
  assert.equal(await card.locator(".cardSwitch").count(), 0);
  await page.locator("dialog").getByRole("button", { name: "Пауза" }).click();
  await page.goto(url + "invite/abc123");
  await page.getByRole("heading", { name: "Регистрация" }).waitFor();
  await page.waitForFunction(() =>
    [...document.querySelectorAll("input")].some((e) => e.value === "abc123"),
  );
  await page.goto(url + "admin");
  await checkAdmin(page, shot, fit);
  await page.goto(url);
  await page.getByRole("heading", { name: "Моя волна" }).waitFor();
  await page.locator(".waveTitle").waitFor();
  assert.equal(await page.locator(".mini").count(), 0);
  await stop();
  // WebKit's offline emulation also intercepts navigation. Shut the origin down
  // to verify an actual launch from Cache Storage with no server available.
  await page.reload();
  await page.getByRole("heading", { name: "Загрузки" }).waitFor();
  await page.locator(".offlineBadge .ghost-offline").waitFor();
  await page.locator(".row .item").first().waitFor();
  await shot("ghost-offline");
  await page.locator(".row .item").first().click();
  await page
    .locator(".mini .ghost-dance img")
    .first()
    .evaluate((img) => img.decode());
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  assert.deepEqual(errors, []);
  console.log(engine.name(), "passed");
} catch (e) {
  console.error((await page.locator("body").innerText()).slice(0, 600));
  throw e;
} finally {
  await stop();
  await browser.close();
}
