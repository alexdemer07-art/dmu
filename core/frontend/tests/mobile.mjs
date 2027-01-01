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
  await page.goto(url);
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
  await page.locator(".tile").first().waitFor();
  await shot("home");
  await fit();
  await page.locator(".tile button").first().click();
  await btn("Пауза").waitFor();
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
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
  await shot("player");
  await page
    .locator("dialog")
    .getByRole("button", { name: "Следующий" })
    .click();
  await page.locator("dialog").getByText("Запись 2").waitFor();
  await page
    .locator("dialog")
    .getByRole("button", { name: "Очередь", exact: true })
    .click();
  await page.locator("dialog .row").last().getByLabel("Выше").click();
  await btn("Закрыть").click();
  await btn("Поиск").click();
  await page.getByRole("searchbox").fill("Студия");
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
  await btn("Главная").click();
  await btn("Слушать").click();
  await page.locator(".mini .item").click();
  await page.locator("dialog").getByText("Запись 1").waitFor();
  await btn("Настройки звука").click();
  await page.getByLabel("DJ-режим «Волны»").check();
  await page.locator("dialog .backPlayer").click();
  await page.waitForFunction(
    () => document.querySelector("audio").currentTime > 0.1,
  );
  await page.evaluate(() => (document.querySelector("audio").currentTime = 23));
  await page.locator("dialog").getByText("Запись 2").waitFor();
  await page.locator("dialog").getByRole("button", { name: "Пауза" }).click();
  await page.goto(url + "invite/abc123");
  await page.getByRole("heading", { name: "Регистрация" }).waitFor();
  await page.waitForFunction(() =>
    [...document.querySelectorAll("input")].some((e) => e.value === "abc123"),
  );
  await page.goto(url + "admin");
  await page.getByText("Слушатели").waitFor();
  await page.goto(url);
  await page.locator(".tile").first().waitFor();
  await stop();
  // WebKit's offline emulation also intercepts navigation. Shut the origin down
  // to verify an actual launch from Cache Storage with no server available.
  await page.reload();
  await page.getByRole("heading", { name: "Загрузки" }).waitFor();
  await page.locator(".row .item").first().click();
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
