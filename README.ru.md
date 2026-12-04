<p align="center"><img src="/assets/SRAico.png" alt="Логотип StarRailAssistant"></p>
<p align="center">
    <img src="https://img.shields.io/badge/platform-Windows-blue" alt="Платформа: Windows">
    <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-skyblue">
    <img alt=".NET 10.0" src="https://img.shields.io/badge/.NET-10.0-purple">
    <img alt="Загрузки GitHub за всё время" src="https://img.shields.io/github/downloads/Shasnow/StarRailAssistant/total">
    <img alt="Версия GitHub" src="https://img.shields.io/github/v/release/Shasnow/StarRailAssistant">
    <a href="https://mirrorchyan.com/zh/projects?rid=StarRailAssistant&source=sra-readme">
        <img alt="Mirror酱" src="https://img.shields.io/badge/Mirror%E9%85%B1-%239af3f6?logo=countingworkspro&logoColor=4f46e5">
    </a>
    <a href="https://pypi.org/project/starrailassistant/">
      <img alt="Версия PyPI" src="https://img.shields.io/pypi/v/starrailassistant">
    </a>
</p>
<p align="center"><a href="https://starrailassistant.top"><b>Главная</b></a> | <a href="README.ru.md"><b>Русский</b></a> | <a href="README.en.md"><b>English</b></a> | <a href="README.md"><b>中文</b></a></p>

#### [Решение проблем](https://starrailassistant.top/getting-started/trouble-shooting/) | [FAQ](https://starrailassistant.top/getting-started/faq/) | [Скачивание и установка](https://starrailassistant.top/getting-started/download/) | [Начало работы](https://starrailassistant.top/getting-started/getting-started/)

> Сайт документации пока доступен только на китайском языке.

# 🌟 StarRailAssistant (SRA)

🎮 Помощник для автоматизации Honkai: Star Rail.
Если при использовании SRA возникли проблемы, сначала прочитайте [руководство по их решению](https://starrailassistant.top/getting-started/trouble-shooting/).

Если проект вам полезен, поддержите его звёздочкой ⭐!

## ❓ Что такое SRA?

🤖 Программа на основе распознавания изображений, которая помогает выполнять повседневные задачи в Honkai: Star Rail — от запуска игры до выхода из неё.

![Главное окно StarRailAssistant](https://starrailassistant.top/_astro/softwaremain2.C3xP9Cen_6MuUy.webp)

## ⚠️ Отказ от ответственности

Это внешний инструмент для автоматизации игрового процесса в Honkai: Star Rail.
Он предназначен для взаимодействия с игрой только через существующий пользовательский интерфейс с соблюдением применимых законов и правил.
Программа не предназначена для нарушения игрового баланса или получения нечестного преимущества.
Она не изменяет игровые файлы или код.

Программа имеет открытый исходный код, распространяется бесплатно и предназначена только для обучения и обмена опытом.
Право окончательного толкования условий проекта остаётся за командой разработчиков.
Проект и команда разработчиков не несут ответственности за проблемы, возникающие при использовании программы.
Если кто-то использует SRA для платного прохождения игры за вас, плата может взиматься за оборудование, затраченное время и другие расходы. Проблемы и последствия таких услуг не относятся к ответственности проекта.

Обратите внимание на [заявление miHoYo о честной игре в Honkai: Star Rail](https://sr.mihoyo.com/news/111246?nav=news&type=notice):

> «Строго запрещено использовать читы, ускорители, скрипты и другие сторонние инструменты, нарушающие принципы честной игры».
>
> «При обнаружении нарушений miHoYo, в зависимости от их тяжести и количества, принимает меры вплоть до изъятия неправомерно полученных преимуществ, заморозки игрового аккаунта и постоянной блокировки аккаунта».

## ✨ Возможности

* 🎯 **Запуск игры**
  * Укажите путь к игре, логин и пароль — SRA выполнит запуск и вход. Поддерживается сервер Bilibili.
* ⚡ **Расходование энергии Освоения**
  * Выбирайте уровни, количество и порядок прохождений. Поддерживается автоматический подбор уровней и числа попыток по целям развития персонажей.
* 🎁 **Получение наград**
  * Ежедневная тренировка, Честь Безымянных, награды за использование персонажей поддержки, промокоды, поручения, награды за вход, почта и многое другое.
* 🚀 **Набор очков Расходящейся вселенной**
  * Автоматическая остановка при достижении недельного лимита очков и получение соответствующих наград.
* 🎲 **Валютные войны**
  * Автоматизация стандартных партий и режима разгона; победа на максимальной сложности не гарантируется.
  * Подбор старта по инвестиционной среде, инвестиционной стратегии, имени и модификаторам босса, например Совастьяна (叽米) или Авантюрина (砂金).
  * Также доступно расширение [CurrencyWarsPlus](extensions/currency_wars_plus/cw_plus/README.md) от **YukkiSSYB**; описание и настройки приведены в его документации.
* 🚪 **Выход из игры**
  * При желании — закрытие SRA и выключение компьютера.
* 📖 **Автоматическое прохождение диалогов**
  * Просмотр сюжета без ручного пролистывания; поддерживается пропуск.
* 🔄 **Переключение между аккаунтами**
* **Облачная Honkai: Star Rail (云星穹铁道)**
  * Поддержка китайской облачной версии игры для работы в фоне.

## ⚠️ Важные замечания

* 🌐 **Язык игры**: для распознавания используйте **упрощённый китайский — 简体中文**. Русский интерфейс SRA не означает поддержку русского языка игры.
* 📺 **Требования к разрешению**:
  * Если разрешение экрана **выше 1080p**, запускайте игру в **оконном режиме 1920×1080**, иначе возможны ошибки распознавания!
  * Если разрешение экрана **равно 1080p**, запускайте игру в **полноэкранном режиме 1920×1080**, иначе возможны ошибки распознавания!
* 🖱️ **Важно**: **во время выполнения задач не выполняйте другие действия мышью и клавиатурой!**

## 🚀 Как начать пользоваться SRA?

⬇️ Скачать: [SRA](https://github.com/Shasnow/StarRailAssistant/releases/latest)

Описание выпусков и вариантов загрузки: [ChangeLog2.0.md](ChangeLog2.0.md).

Требования к среде выполнения:

Для версий, содержащих `StarRailAssistant_DesktopDLC`, требуется [.NET Desktop Runtime 10.0](https://dotnet.microsoft.com/ru-ru/download/dotnet/10.0).

Для версий, содержащих `StarRailAssistant_ServerDLC`, требуется [ASP.NET Core Runtime 10.0](https://dotnet.microsoft.com/ru-ru/download/dotnet/10.0).

* Скачайте файл `StarRailAssistant_vX.X.X.zip` со страницы Releases — *всё уже подготовлено*. Распакуйте архив в удобную папку и запустите `SRA.exe`!
* Для WebUI отдельная загрузка не нужна: он встроен в полный пакет с сервером `StarRailAssistant_vX.X.X.zip` (либо установите `ServerDLC`). После распаковки WebUI обслуживается самим сервером — запустите сервер и откройте интерфейс в браузере.
* Для запуска SRA из исходников прочитайте [руководство для участников](CONTRIBUTING.md).

## 🐳 Запуск в Docker

В контейнере нет рабочего стола, поэтому доступен только режим **облачной игры**; такой вариант подходит для долгой работы на Linux-сервере или NAS.

```bash
docker compose up -d          # по умолчанию тянет ghcr.io/shasnow/starrailassistant:beta
```

Откройте <http://localhost:5073> — это WebUI; войдите с токеном `SRA_ACCESS_TOKEN` из `docker-compose.yml` (перед публикацией в интернет обязательно смените значение по умолчанию).

* **Теги образов**: `beta` (предрелиз), `latest` (стабильный), `v<версия>`, `sha-<хеш>`; зафиксировать версию можно через `SRA_IMAGE_TAG`.
* **Сохранение данных**: том `sra-data` монтируется в `/root/.config/SRA` (`settings.json`, `configs/`, `cache/`, сессия облачной игры лежит в `cache/selenium_profile`), том `sra-log` — в `/app/log`.
* **Готово к работе**: в образ входят Chromium и chromedriver, при первом запуске входной скрипт сам записывает в настройки включение облачной игры, путь к браузеру и безголовый режим; аккаунты и пароли задаются в WebUI (хранятся в зашифрованном виде).
* **Локальная сборка**: `docker build -t sra-server:local .`, затем укажите этот образ в `image:` (или раскомментируйте `build: .`).
* **Переменные окружения**: `SRA_ACCESS_TOKEN` (пустое значение открывает весь `/api`), `SRA_HOST`, `SRA_PORT`, `SRA_LOG_LEVEL`, `SRA_VISITOR_MODE`.
* Локальный игровой режим опирается на оконные дескрипторы Win32 и в Linux-контейнере не работает; пользователям Windows по-прежнему стоит использовать настольную версию.

## 🐛 Нашли ошибку?

Мы не можем гарантировать безупречную работу кода — для этого и существуют **`issues`**.

* 📝 Сообщить об ошибке через **`issues`**: <https://github.com/Shasnow/StarRailAssistant/issues>
* 📧 Написать по **электронной почте**: <yukikage@qq.com>
* 💬 Или присоединиться к тестовой QQ-группе **994571792** — китайскоязычному сообществу, где можно:
    * ~~⚡ Скачивать быстрее~~
    * 🆕 Раньше узнавать об обновлениях
    * 💌 Получать оперативные ответы на отзывы и предложения
    * 🤝 Общаться с разработчиками, знакомыми с `Python`, `Java`, `C/C++`, `SQL`, `C#`, `Go`, `Vue3`, `HTML`, `JavaScript`, `CSS`, `TypeScript`
    * ✨ Обсуждать магию дружбы с **`Сумеречной Искоркой`**
    * 🎮 Бездельничать вместе с **`Цинцюэ`**
    * 😺 Ощутить заботу **`нежной кошкодевочки`**
    * 🧠 Получить психологическую поддержку от **`Юмэмидзуки Мидзуки`**
* Будем рады вашим отзывам и предложениям по любому из этих каналов!

## 🤝 Как помочь проекту

Прочитайте [руководство для участников](CONTRIBUTING.md).

----------------------------------------------------------------------------------------------

## 🙏 Участники

Спасибо всем участникам за вклад в проект!

<a href="https://github.com/Shasnow/StarRailAssistant/graphs/contributors">

  <img src="https://contrib.rocks/image?repo=Shasnow/StarRailAssistant" alt="Участники StarRailAssistant"/>

</a>

## ⭐ История звёзд

<a href="https://www.star-history.com/?repos=Shasnow%2FStarRailAssistant&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=Shasnow/StarRailAssistant&type=date&theme=dark&legend=top-left&sealed_token=-d1hfRmVNv67qW-5NaLnQpmr58Vatft_y975chPsQxz3vrLBmXMjqH_G2XuU9t1rwl-NqjNBgKKmYL_3inwquYr1j0QEtL-uiclG-hR18uUPLcpm2mb92g" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=Shasnow/StarRailAssistant&type=date&theme=light&legend=top-left&sealed_token=-d1hfRmVNv67qW-5NaLnQpmr58Vatft_y975chPsQxz3vrLBmXMjqH_G2XuU9t1rwl-NqjNBgKKmYL_3inwquYr1j0QEtL-uiclG-hR18uUPLcpm2mb92g" />
   <img alt="График истории звёзд" src="https://api.star-history.com/chart?repos=Shasnow/StarRailAssistant&type=date&theme=light&legend=top-left&sealed_token=-d1hfRmVNv67qW-5NaLnQpmr58Vatft_y975chPsQxz3vrLBmXMjqH_G2XuU9t1rwl-NqjNBgKKmYL_3inwquYr1j0QEtL-uiclG-hR18uUPLcpm2mb92g" />
 </picture>
</a>

----------------------------------------------------------------------------------------------
