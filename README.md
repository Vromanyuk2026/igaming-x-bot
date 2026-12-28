# iGaming News → X бот

Раз в день GitHub Actions запускает `bot.py`:
1. собирает свежие новости (за 36 ч) из RSS-лент в `feeds.txt`;
2. Claude (модель `claude-opus-5-6`) выбирает самую значимую новость и пишет твит на английском в тоне «журналист со своим мнением», соблюдая правила X по гемблингу;
3. твит + ссылка на источник публикуются в X **через Buffer** (сразу, режим shareNow). Запасной вариант — напрямую через X API;
4. ссылка запоминается в `posted.json`, чтобы не повторяться.

Стоимость: GitHub Actions — $0; Claude — ~$1–3/мес на Opus 5.6 (или ~$0.05/мес на Haiku 5.5); Buffer — бесплатный план.

---

## ЧТО НУЖНО СДЕЛАТЬ (по шагам)

### Шаг 1. Аккаунт GitHub и репозиторий (10 мин)
1. Зарегистрируйтесь на https://github.com (если нет аккаунта).
2. Нажмите **New repository** → имя `igaming-x-bot` → **Private** → Create.
3. На странице репозитория: **Add file → Upload files** → перетащите ВСЕ файлы из папки
   `C:\Users\fenix\igaming-x-bot` (включая папку `.github` — её удобнее создать вручную, см. ниже) → **Commit changes**.
   - Папка `.github` скрытая и может не перетащиться. Тогда: **Add file → Create new file**,
     в имени введите `.github/workflows/daily-tweet.yml`, вставьте содержимое файла, Commit.

### Шаг 2. Ключ Claude API (5 мин)
1. Зайдите на https://platform.claude.com → зарегистрируйтесь.
2. **Billing** → пополните баланс на минимальную сумму ($5 хватит на много месяцев).
3. **API Keys → Create Key** → скопируйте ключ (`sk-ant-...`). Он показывается один раз.

### Шаг 3. Buffer (5 мин) — ОСНОВНОЙ способ публикации
1. На https://buffer.com: **Channels → Connect → X (Twitter)** → авторизуйте аккаунт бота.
   Канал X в Buffer должен быть ровно один (если несколько — см. `BUFFER_CHANNEL_ID` ниже).
2. Откройте https://publish.buffer.com/settings/api → создайте API-ключ.
   Никому его не пересылайте — сразу в GitHub Secrets (шаг 5).
3. Шаг 3-X ниже **пропустите** — developer-кабинет X не нужен.

### Шаг 3-X. (Только если НЕ используете Buffer) Доступ к X API (15–20 мин)
1. Войдите в X **под тем аккаунтом, от имени которого будут твиты**.
2. Откройте https://developer.x.com → **Developer Portal** → зарегистрируйтесь
   (выберите бесплатный тариф / pay-per-use; в описании использования напишите честно, например:
   *"Automated account that posts one daily commentary tweet about iGaming industry news (regulation, M&A). No promotion of gambling."*).
3. В созданном приложении: **User authentication settings → Set up**:
   - App permissions: **Read and write**
   - Type of App: **Web App, Automated App or Bot**
   - Callback URL: `https://example.com`, Website URL: любой ваш сайт или профиль X → Save.
4. Вкладка **Keys and tokens**:
   - **API Key and Secret** → Generate → сохраните оба (это `X_API_KEY`, `X_API_SECRET`).
   - **Access Token and Secret** → Generate → сохраните оба (`X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`).
   - ВАЖНО: Access Token генерировать ПОСЛЕ включения Read and write. Если генерировали раньше — Regenerate.
5. Проверьте в портале условия тарифа (лимиты/цена за пост). При pay-per-use пополните баланс.

### Шаг 4. Пометка автоматизированного аккаунта в X (2 мин) — по правилам X
В X: **Settings → Your account → Account information → Automation** → укажите свой
основной аккаунт как управляющий. Появится метка «Automated». Это требование правил X для ботов.

### Шаг 5. Секреты в GitHub (5 мин)
Репозиторий → **Settings → Secrets and variables → Actions → New repository secret**.

**Вариант Buffer (основной) — 2 секрета:**

| Имя | Значение |
|---|---|
| `ANTHROPIC_API_KEY` | ключ из шага 2 |
| `BUFFER_API_KEY` | ключ Buffer из шага 3 |
| `BUFFER_CHANNEL_ID` | *необязательно.* Нужен, только если в Buffer подключено несколько X-аккаунтов: бот напишет в логе список id — вставьте нужный |

**Ключ LiteLLM вместо ключа Anthropic (необязательно):**

| Имя | Значение |
|---|---|
| `ANTHROPIC_API_KEY` | ключ LiteLLM (`sk-...`) |
| `ANTHROPIC_BASE_URL` | адрес прокси LiteLLM, например `https://litellm.example.com` (без `/v1/messages`) |

Если имя модели в LiteLLM отличается от `claude-opus-5-6`, задайте его в переменной `CLAUDE_MODEL`
(вкладка **Variables**). Без `ANTHROPIC_BASE_URL` бот ходит напрямую в Anthropic.

**Вариант X API (запасной)** — вместо `BUFFER_API_KEY` четыре секрета: `X_API_KEY`, `X_API_SECRET`, `X_ACCESS_TOKEN`, `X_ACCESS_TOKEN_SECRET`.
Если задан `BUFFER_API_KEY`, бот всегда публикует через Buffer.

### Шаг 6. Разрешить запись в репозиторий
**Settings → Actions → General → Workflow permissions → Read and write permissions** → Save.
(Нужно, чтобы бот сохранял `posted.json`.)

### Шаг 7. Тестовый запуск без публикации
1. Вкладка **Actions** → слева **Daily iGaming tweet** → **Run workflow**.
2. Галочка **Dry run** включена (по умолчанию) → Run.
3. Откройте запуск → шаг *Generate and post tweet* → в логе будет `[buffer] X channel: @ваш_аккаунт`
   (значит ключ Buffer рабочий), выбранная новость и текст твита.
   Проверьте: тон, длина, нет ли промо. Запустите 2–3 раза.

### Шаг 8. Боевой запуск
**Run workflow** → снимите галочку **Dry run** → Run. Проверьте, что твит появился в X.
Дальше бот работает сам: каждый день в 09:00 UTC (12:00 МСК).

---

## Обслуживание

- **Изменить время**: строка `cron` в `.github/workflows/daily-tweet.yml` (время в UTC). GitHub может запускать с задержкой до 15–30 минут — это нормально.
- **Добавить/убрать источники**: правьте `feeds.txt`. В логе видно, сколько записей дала каждая лента; ленты с `0 entries` можно удалить.
- **Изменить тон/правила**: `SYSTEM_PROMPT` в `bot.py`.
- **Дешевле**: Settings → Secrets and variables → Actions → вкладка **Variables** → New repository variable:
  имя `CLAUDE_MODEL`, значение `claude-haiku-5-5` (качество текста будет проще). Удалите переменную, чтобы вернуть Opus.
- **Ошибки**: GitHub пришлёт письмо, если запуск упал. Частые причины (Buffer):
  - `Buffer HTTP 401` — неверный/отозванный ключ Buffer → создайте новый и обновите секрет;
  - `No X (twitter) channel connected` / `X rejected the post` — переподключите X в Buffer (Channels → Reconnect);
  - `LimitReachedError` — лимит бесплатного плана Buffer.

  Частые причины (X API напрямую):
  - `401/403` от X — неверные токены или нет прав Read and write (перегенерируйте Access Token);
  - `402/429` от X — исчерпан лимит/баланс тарифа X;
  - ошибка Anthropic `credit balance` — пополните баланс Claude.
- **Важно**: GitHub отключает cron в репозиториях без активности 60 дней. Бот сам коммитит `posted.json` после каждого поста, так что активность есть; но если придёт письмо «scheduled workflow disabled» — нажмите *Enable workflow* во вкладке Actions.
- Данные запросов к Claude Opus 5.6 хранятся у Anthropic 30 дней (требование модели) — для публичных новостей это не проблема.
