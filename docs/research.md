# На чём основаны решения

Собрано 23.12.2026. Рядом с источником сказано, что из него взято. Где есть только опыт одного автора, так и написано.

## Почему проверяющему ничего не рассказывают и почему это другая модель

- [BrokenMath](https://arxiv.org/abs/2510.04721), 10.2025. Модели склонны соглашаться с тем, что им сказали: на неверных теоремах лучшая из проверенных поддакивала в 29 % случаев. Опыт про математику, перенос на ревью мой.
- [More Rounds, More Noise](https://arxiv.org/abs/2603.16244), 17.03.2026. Когда проверяющий в несколько заходов задавал вопросы автору, ложных находок стало на 62 % больше (8,5 против 5,2), а настоящих лишь немного.
- [When Does a Second Model Help?](https://arxiv.org/abs/2610.01471), 01.10.2026. Claude вместе с моделью другой компании нашли 56,7 % подложенных ошибок, два ревью Claude 42,7 %. Оговорка из той же работы: два ревью более сильной модели пара заметно не обошла.
- [Cross-Context Review](https://arxiv.org/abs/2603.12123), 12.03.2026. Проверка в свежей сессии точнее повторной проверки в той же (F1 28,6 против 21,7 %). Преимущество над одной проверкой в той же сессии не доказано.
- [Do Specialist Agents Help Code Verifiers?](https://arxiv.org/abs/2511.16708), версия от 04.12.2026. Четыре «специалиста» с ролями на одной модели не лучше одного проверяющего. Поэтому ролей здесь нет.
- [Debug2Fix](https://arxiv.org/abs/2602.18571), 20.02.2026. Когда правки запрещали до расследования, исправленных ошибок становилось больше на 10–13 пунктов, например 85,5 % вместо 75,7 %. Поэтому до исправления стоит диагноз.

## Почему круги узкие и их не больше трёх

- [How the Claude Code team does code review](https://claude.dev/blog/solving-code-review-at-anthropic/), Anthropic, 15.10.2026. Один пулреквест прошёл за ночь больше пятидесяти кругов. 59 % того, на что указывал проверяющий, было в коде с первого круга. После изменений (предел в три круга, дальше только новые правки, без повторов, класс ошибки вместо одного места) доля тех, кому нужно пять кругов и больше, упала с 8,9 до 1,5 %. Меняли сразу несколько вещей, вклад каждой не известен.
- [Is Three the Magic Number?](https://arxiv.org/abs/2607.05197), 06.07.2026. Первые три-четыре попытки исправления дают почти всю пользу. Прочитана только аннотация.
- [Looping Is Not Reliability](https://arxiv.org/abs/2607.24604), 27.07.2026. После второй правки верных решений стало меньше: 0,820 против 0,673. Прочитана только аннотация.
- [Claude Code review loop](https://www.crichter.io/blog/claude-code-review-loop/), Christian Richter, 11.11.2026, обновлено 18.12.2026. Пока чинилось почти всё, каждое исправление давало новый код для следующего проверяющего. После правила «чинить только то, что нарушает записанное» 25 из 28 циклов закончились до предела. Опыт одного автора за неделю.
- Два собственных ночных цикла автора скилла: шесть кругов, хотя с третьего ничего важного уже не было, и больше семи кругов, где исправления выросли в несколько раз больше самой задачи.

## Почему «готово» — это сценарии, а не тишина

- [Don't trust "done"](https://dev.to/morganvale/dont-trust-done-a-two-model-review-gate-for-ai-coding-agents-12l3), 21.10.2026. Признаки готовности записаны до начала работы. Опыт одного автора на одном примере.
- [The overengineering problem](https://dev.to/loach2009/the-overengineering-problem-in-ai-driven-development-teaching-ai-agents-when-to-stop-3i1h), 04.12.2026. Требование «ноль замечаний» само порождает лишние правки. Предел кругов не означает одобрения. Предложение автора, без замеров.

## Почему исправление начинается с причины и с вопроса «что оно добавляет»

- [4 questions to ask before fixing an AI reviewer's findings](https://evilmartians.com/chronicles/4-questions-to-ask-before-fixing-an-ai-reviewers-findings-and-the-humanness-of-saying-no), Evil Martians, 15.12.2026. Перечислить новые состояния и побочные действия. Третье исправление одного механизма — остановиться.
- [Ending the infinite AI code review loop](https://dev.to/taoufiqlotfi/ending-the-infinite-ai-code-review-loop-1nb4), 17.12.2026. Пятнадцать кругов за 26 часов, пока остановку не стал решать скрипт. Опыт одного автора.

## Как узнать ключ внутри файла

- [Правила gitleaks](https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml), взяты 23.12.2026. Отсюда начала ключей большинства сервисов и длины у тех, где она постоянная. Правило «слово key рядом с любой строкой» не взято: на открытых проектах оно почти всегда срабатывало на обычные имена из кода.
- [Детекторы TruffleHog](https://github.com/trufflesecurity/trufflehog/tree/main/pkg/detectors), прочитано 24.12.2026. Точный вид ключей Resend (`re_`, 8 знаков, `_`, 24 знака), SendGrid и npm.
- [Authenticating](https://discordpy-self.rtfd.io/en/latest/authenticating.html), discord.py-self. Первая часть токена Discord — номер пользователя в base64, поэтому вид у неё узнаваемый. Сам Discord этого не описывает. Прочитана только выдержка.
- [Secret formats](https://openrouter.ai/docs/guides/features/guardrails/secret-formats), OpenRouter, прочитано 23.12.2026. Короткий список того, что скрывают перед отправкой в модель. Из него взята сама мысль заменять ключ, а не закрывать файл.
- [Token formats](https://developers.cloudflare.com/fundamentals/api/get-started/token-formats/), Cloudflare, прочитано 23.12.2026. Новые начала `cfut_`, `cfat_`, `cfk_`.
- [Stateless GitHub App installation tokens](https://github.blog/changelog/2026-10-02-stateless-github-app-installation-tokens-rolled-out/), GitHub, 02.10.2026. Токены `ghs_` стали длиной около 520 знаков и с точками внутри, поэтому длина здесь не проверяется. Прочитана только выдержка.
- [API keys](https://supabase.com/docs/guides/api/api-keys), Supabase. Вид `sb_secret_…`. Прочитана только выдержка.
- [I created a Gemini API key and got AQ. instead of AIza](https://dev.to/rapls/i-created-a-gemini-api-key-and-got-aq-instead-of-aiza-3dp3), лето 2026. Новые ключи Gemini начинаются с `AQ.`. Опыт одного автора, но то же пишут на форуме Google.

## Как устроен Codex

Проверено запусками на Codex CLI 0.179.0, 23.12.2026.

- `codex exec` принимает профиль доступа через `-c default_permissions` и `-c permissions.<имя>`. Закрытыми оказались `~/.ssh`, другие проекты и сеть. Доступ можно дать к одному файлу.
- `shell_environment_policy.inherit="core"` не пропускает переменные вроде ключей.
- `--ignore-user-config` не отключает общие указания из `~/.codex/AGENTS.md`.
- Остаток лимитов отдаёт `codex app-server`, запрос `account/rateLimits/read`. Модель при этом не вызывается.
- Без модели и без входа его можно запустить целиком: `model_provider` указывает на свой маленький сервер, который отвечает по образцу Responses API. Так устроен `tests/test_sandbox.py`.
- Песочница macOS описана в исходниках той же версии: [что открывает `:minimal`](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/sandboxing/src/seatbelt_read_only_platform_defaults.sbpl) и [как собираются права](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/sandboxing/src/seatbelt.rs). Открыты системные папки и `/Applications`, общая `/tmp` открыта и на запись. Закрыты `/Library/Developer`, где лежат настоящие `git` и `python3`, и всё в Homebrew, кроме `lib`. Писать через ссылку в пути нельзя.
- Перед работой Codex запускает оболочку пользователя и записывает её функции и псевдонимы в файл ([снимок](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/core/src/shell_snapshot.rs)). На Linux этот файл командам в песочнице не виден, проверено запуском. Выключается через `features.shell_snapshot`.
- `mktemp`, `xcrun` и `clang` на маке не смотрят на `TMPDIR`: они спрашивают у системы папку, общую для всех программ пользователя ([исходник Apple](https://github.com/apple-oss-distributions/Libc/blob/main/gen/confstr.c)). Переменная `DIRHELPER_USER_DIR_SUFFIX` даёт программе свою папку внутри общей. Apple её не описывает, но так делал [WebKit](https://github.com/WebKit/WebKit/blob/safari-7618-branch/Source/WebKit/Shared/mac/AuxiliaryProcessMac.mm). Проверено запуском на macOS 15 и 26. Перестанет действовать — `mktemp` в песочнице откажет, но общая папка не откроется.
- [Windows sandbox](https://learn.chatgpt.com/docs/windows/windows-sandbox.md), OpenAI, прочитано 24.12.2026. Песочниц три: `mxc`, `elevated`, `unelevated`. `mxc` появилась в Windows 11 со сборок 26100.9278 и 26200.9278, и Microsoft включает её постепенно. Остальное о ней измерено запусками на Windows 11 26200.10251: домашняя папка, другие папки диска, временные файлы, сеть, буфер обмена и сохранённые пароли закрыты; программы из Git Bash не стартуют; на диске `D:` git не может узнать, где он находится.
- `gpt-6-luna` с усилием `low` и схемой ответа вернула пустой список, не выполнив ни одной команды. Поэтому ответ без единой команды скрипт ревью не считает.
