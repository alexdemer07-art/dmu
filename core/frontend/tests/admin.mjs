import assert from "node:assert/strict";

// Runs only against the temporary DB created in tests/server.py.
export async function checkAdmin(page, shot, fit) {
  const button = (name, root = page) =>
    root.getByRole("button", { name, exact: true });
  const section = (name) =>
    page.getByRole("link", { name, exact: true }).click();
  const dialog = page.locator("dialog[open]");
  await page.getByRole("heading", { name: "Слушатели", exact: true }).waitFor();
  for (const [width, height] of [
    [320, 568],
    [768, 1024],
    [1440, 900],
    [390, 844],
  ]) {
    await page.setViewportSize({ width, height });
    await fit();
  }
  await button("7 дней").click();
  const slider = page.getByRole("slider");
  assert.equal(await slider.getAttribute("max"), "6");
  await slider.press("Home");
  assert.equal(await slider.inputValue(), "0");
  await button("По часам").click();
  assert.equal(await slider.getAttribute("max"), "23");
  await button("Источники").click();
  await button("Артисты").click();
  await section("Приглашения");
  await button("Пригласить слушателя").click();
  await dialog.locator("select").selectOption("72");
  await dialog.locator("input").fill("3");
  await fit();
  await shot("admin-create");
  await button("Создать ссылку").click();
  const value = await dialog.getByLabel("Ссылка приглашения").inputValue();
  assert.ok(value.startsWith("http://localhost:8877/invite/"));
  await button("Готово").click();
  await page.locator(".inviteRow").getByText("0 из 3").waitFor();
  const guest = await page.context().browser().newContext();
  try {
    const credentials = {
      username: "reviewer",
      password: "only-for-local-tests",
    };
    const post = async (path, data) =>
      (
        await guest.request.post("http://localhost:8877/api/auth/" + path, {
          data,
        })
      ).json();
    assert.equal(
      (
        await post("register", {
          ...credentials,
          code: value.split("/").at(-1),
        })
      )["subsonic-response"].status,
      "ok",
    );
    assert.equal(
      (await post("login", credentials))["subsonic-response"].status,
      "ok",
    );
    await page.reload();
    await page.locator(".inviteRow").getByText("1 из 3").waitFor();
    await shot("admin-links");
    await page.locator(".inviteRow button").click();
    await button("Отозвать", dialog).click();
    await button("Архив · 1").click();
    await page.locator(".inviteRow").getByText("Отозвано").waitFor();
    await section("Слушатели");
    await page.getByRole("searchbox").fill("rev");
    const member = page
      .locator("button.personLine")
      .filter({ hasText: "reviewer" });
    await member.waitFor();
    assert.equal(await page.locator("button.personLine").count(), 1);
    for (const [width, height] of [
      [320, 568],
      [1024, 768],
      [390, 844],
    ]) {
      await page.setViewportSize({ width, height });
      await fit();
    }
    for (const [action, status] of [
      ["Завершить сеансы", "Офлайн"],
      ["Закрыть доступ", "Доступ закрыт"],
      ["Вернуть доступ", "Офлайн"],
    ]) {
      await member.click();
      await button(action, dialog).click();
      await button(action, dialog).click();
      await dialog.waitFor({ state: "hidden" });
      await member.getByText(status, { exact: true }).waitFor();
    }
    await page.getByLabel("Статус доступа").selectOption("Доступ закрыт");
    await page.getByText("Слушателей с такими параметрами нет").waitFor();
  } finally {
    await guest.close();
  }
}
