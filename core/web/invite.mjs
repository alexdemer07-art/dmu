// Страница регистрации по инвайту. Логика та же, что в app.mjs: пароль уходит
// один раз в теле запроса, дальше браузер носит только HttpOnly-cookie.

import { apiUrl, errorMessage, inviteCodeFromPath, requestHeaders } from './lib.mjs';

const $ = (id) => document.getElementById(id);

const code = inviteCodeFromPath(location.pathname);

function fail(text) {
  $('error').textContent = text;
}

async function post(path, body) {
  const response = await fetch(apiUrl(path), {
    method: 'POST',
    credentials: 'same-origin',
    headers: requestHeaders('POST', { 'Content-Type': 'application/json' }),
    body: JSON.stringify(body),
  });

  if (response.status === 403) {
    throw new Error('Сервер отклонил запрос (CSRF). Обнови страницу и попробуй снова');
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    throw new Error('Сервер ответил не JSON');
  }

  const sr = data['subsonic-response'];
  if (sr?.status === 'failed') throw new Error(errorMessage(data));
  if (data.status === 'failed') throw new Error(errorMessage(data));
  return sr || data;
}

if (!code) {
  // Сюда можно попасть, только набрав адрес руками: без кода регистрировать нечего.
  fail('В ссылке нет кода приглашения. Попроси у владельца новую ссылку.');
  $('submit').disabled = true;
}

$('form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!code) return;

  const username = $('username').value.trim();
  const password = $('password').value;
  const button = $('submit');

  fail('');
  button.disabled = true;
  button.textContent = 'Создаю…';

  try {
    await post('auth/register', { code, username, password });
  } catch (err) {
    fail(err.message);
    button.disabled = false;
    button.textContent = 'Создать аккаунт';
    return;
  }

  try {
    // Сразу входим тем же паролем: человек только что его придумал, и
    // заставлять вводить его второй раз — лишний шаг на ровном месте.
    await post('auth/login', { username, password });
  } catch {
    // Регистрация прошла, вход — нет: обычная форма входа на главной ещё есть.
    location.replace('/');
    return;
  }

  location.replace('/');
});

if (code) $('username').focus();
