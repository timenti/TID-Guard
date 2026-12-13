[TID Guard](../README.md)　 / 　[Установка](SUITE.md)　 / 　[Каталог MCP](TOOLS.md)

# Архитектура TID Guard для разработчиков

[**Скачать десять схем одним HTML-файлом**](https://github.com/timenti/TID-Guard/releases/download/v0.4.3/TID-Architecture.html) · Внутри работают переключение стрелками, изменение масштаба и перетаскивание. Для просмотра интернет не требуется.

**Ревизия 0.4.3.** Подписи на стрелках обозначают протокол, метод или событие. В диаграммах последовательности время идёт сверху вниз. Пунктиром показаны ответы и необязательные связи. Пути вида `/guard/monitors/topology` внутри канала обозначают логические операции. Они не являются отдельными входами через публичный HTTP-сервер.

[01 Процессы](#01-процессы) · [02 Установка](#02-установка) · [03 Вход](#03-вход) · [04 Гости](#04-гости) · [05 Панель](#05-панель) · [06 Канал](#06-канал) · [07 Мониторы](#07-мониторы) · [08 Файлы](#08-файлы) · [09 MCP](#09-mcp) · [10 Проверки](#10-проверки)

## 01 Процессы

`tid-web` и `tid-storage` работают от разных системных пользователей. `tid-s3` использует пользователя Storage и те же данные. Транспорт MCP запускается отдельно. Ни один веб-сеанс Guard не является клиентом MCP.

```mermaid
flowchart TB
  Browser["Браузер"] -->|HTTPS и WSS| Edge["Внешний HTTPS-прокси"]
  Win["Windows Explorer и rclone"] -->|S3 по HTTPS| Edge
  Chat["ChatGPT"] <--> Tunnel["Личный туннель OpenAI"]
  subgraph Device["NanoKVM Pro · Linux"]
    direction TB
    Web["tid-web · Guard<br/>127.0.0.1:28700"]
    Local["User APP / TID<br/>дисплей, сенсор, энкодер"]
    DB[("auth.sqlite3<br/>tid-events.sqlite")]
    Store["tid-storage · HTTP<br/>127.0.0.1:28445"]
    S3["tid-s3 · S3<br/>127.0.0.1:28502"]
    Tree["TreeExchange и VolumeRegistry"]
    Disk[("published / staging / metadata")]
    Native["Сервер Sipeed<br/>HTTPS 127.0.0.1:443"]
    TC["tunnel-client"] <-->|Unix socket| Core["MCPHandler"]
    Local <-->|approval.sock| Web
    Web --> DB
    Local -->|чтение журнала| DB
    Web <-->|HTTP и WebSocket| Native
    Web -->|проверенные операции| Store
    Core <-->|POST /api/mcp| Native
    Store --> Tree
    S3 --> Tree
    Tree --> Disk
  end
  Edge -->|kvm| Web
  Edge -->|storage| Store
  Edge -->|s3| S3
  TC <-->|исходящее соединение| Tunnel
  subgraph Host["Подключённый компьютер"]
    PC["HDMI и USB HID"]
    Projector["Windows Monitor Agent<br/>HTTP 8765"]
    Files["HostBridge<br/>HTTPS 28507"]
    Volumes[("Разрешённые диски")]
    Files --> Volumes
    Projector -->|проекция| PC
  end
  PC -->|HDMI| Native
  Native -->|USB HID| PC
  Web <-->|USB-сеть| Projector
  Tree <-->|USB-сеть| Files
```

| Граница | Вход и реализация | Жизненный цикл |
| --- | --- | --- |
| HTTPS → Guard | [guard_launch.py](../guard/guard_launch.py), [create_app и Gateway](../guard/guard_gateway.py) | Прокси сохраняет Host, передаёт WebSocket и сам устанавливает `X-TID-Client`. Прямой слушатель доступен только на loopback |
| Физическая панель | [main.py](../guard/panel/main.py), [home_loop.py](../guard/panel/home_loop.py), [PhysicalBroker](../guard/guard_physical.py) | Штатный User APP запускает TID. Брокер проверяет UID локального процесса через `SO_PEERCRED` |
| Storage → диски | [HTTP](../storage/exchange_server.py), [S3](../storage/exchange_s3.py), [тома](../storage/exchange_volumes.py) | Один каталог данных, разные протоколы и отдельные правила авторизации |
| Выбор монитора | [guard_monitors.py](../guard/guard_monitors.py), [windows-monitor-agent.ps1](../windows/windows-monitor-agent.ps1) | Используется отдельная USB-сеть. HTTP на 8765 не шифруется. Этот порт нельзя публиковать или переносить в общую сеть |
| Мост MCP | [start.py](../server/start.py), [mcp_extra.py](../server/mcp_extra.py) | Процесс в терминале владельца, отдельный профиль. Список инструментов и вызовы фильтруются независимо |

## 02 Установка

```mermaid
sequenceDiagram
    actor Admin as Владелец
    participant Setup as install.sh и suite.py
    participant Build as bundle.py
    participant Store as first_setup.py
    participant Units as systemd
    participant PC as Setup.cmd
    Admin->>Setup: sh install.sh --suite
    Setup->>Build: sources и проверка манифеста
    Setup->>Setup: Проверить платформу, TLS, дисплей и занятые пути
    alt Есть прежняя установка или конфликт
        Setup-->>Admin: Остановка до записи файлов
    else Чистая система и подтверждение TID
        Setup->>Build: components для домена и USB-сети
        Build-->>Setup: Код и чистый Windows-Setup.zip
        Setup->>Setup: Установить код, User APP и конфигурацию
        Setup->>Store: Создать локальное хранилище и сопряжение
        Store-->>Setup: Персональный пакет только для этого владельца
        Setup->>Units: verify, daemon-reload, enable --now
        Units-->>Setup: Проверка трёх слушателей и approval.sock
        Setup-->>Admin: Файл прокси и путь к приватному ZIP
        Admin->>PC: Перенести ZIP на свой ПК и запустить Setup.cmd
        PC->>PC: Проверить USB, подтвердить диски и выбрать HDMI
    end
```

[Сборщик](../tools/bundle.py) нормализует переводы строк программных исходников за исключением `guard/web`. Файлы веб-клиента сравниваются и копируются побайтово. Для Windows формируются CRLF и BOM в PowerShell. Шаблоны адресов заменяются только в Windows и Storage. Файл `guard/monitor-network.conf` задаёт IP ПК и сеть для Guard.

[Установщик](../tools/suite.py) генерирует три unit-файла, а также конфигурацию прокси для трёх имён. Он не меняет DNS и не запускает внешний HTTPS-прокси. При ошибке запуска служб установщик пытается их остановить и отключить. Созданные ранее каталоги, пользователи и данные сохраняются. Полного транзакционного отката установки нет.

| Где | Содержимое | Можно публиковать |
| --- | --- | --- |
| Репозиторий и `release-files.sha256` | Проверенные исходники и шаблоны | Да |
| `/opt/tid-suite` | Программы, адреса конкретной сети и чистый Windows ZIP | Публикуйте исходный релиз без локальных параметров |
| `/etc/tid-suite/private` | Новые локальные параметры доступа, приватный ZIP Windows | Нет |
| `/var/lib/timenti-session-guard` | База пользователей и журнал | Нет |
| `/var/lib/timenti-exchange` | Данные Storage, метаданные, сопряжение и конфигурация S3 | Нет |
| `/run/timenti-session-guard` | Сокет подтверждения на время работы службы | Не переносится |
| `/var/lib/tid-guard/.tid-guard` | Состояние MCP, отдельная очередь файлов и архив | Нет |

## 03 Вход

[Клиент](../guard/web/assets/login-DLSUI3a3.js) загружает [3D-модель](../guard/web/assets/tid-shell.js). Состояние авторизации ведёт [модуль канала](../guard/web/assets/useSession-BZ166Wm9.js). Анимация реагирует на поля формы и события интерфейса. Решение о доступе принимает шлюз.

```mermaid
sequenceDiagram
    actor U as Пользователь
    participant UI as Браузер
    participant G as Channel
    participant A as AuthStore
    participant M as SMTP
    participant L as Экран Guard
    U->>UI: Открыть страницу
    UI->>G: WebSocket /guard/channel
    G->>G: Проверить Origin и Host
    G-->>UI: hello, protocol 3, ownerSetup
    alt Восстановление пароля или 2FA
        UI->>G: password_reset_start или enroll_start
        G->>A: Проверить текущий TOTP или пароль
        G->>L: Запрос на конкретное действие, до 5 минут
        G-->>UI: Ожидание администратора
        alt Подтверждено на экране устройства
            L-->>G: Решение по текущей заявке
            G->>A: Повторно проверить учётную запись и канал
            G->>M: Отправить код
            UI->>G: Код из письма
            G->>A: confirm_mail
            alt Пароль
                G->>A: reset_local_password
                G-->>UI: Новый вход
            else 2FA
                G->>A: begin_local_enrollment
                G-->>UI: auth_step totp
                UI->>G: enroll_totp
                G->>A: confirm_local_enrollment
            end
        else Отказ, отмена или истечение срока
            G->>A: Отменить проверку без отправки письма
        end
    else Первый владелец
        UI->>G: enroll_start
        G->>A: start_mail и привязка к текущему каналу
        G->>M: Доставить код по TLS
        UI->>G: enroll_mail
        G->>A: confirm_mail
        G->>L: Запрос с ограниченным сроком
        L-->>G: Решение после сверки кода
        alt Подтверждено
            G->>A: begin_local_enrollment
            G-->>UI: auth_step totp
            UI->>G: enroll_totp
            G->>A: confirm_local_enrollment
        else Отказ или истечение времени
            G-->>UI: Отмена процедуры
        end
    else Обычный вход
        UI->>G: auth
        G->>A: authenticate_email
        A-->>G: Principal или отказ
    end
    opt Получен действующий Principal
        G->>G: authorize, проверка правил, finish_grant
        G-->>UI: authorized или guest_wait
    end
```

- **Восстановление.** [AuthStore](../guard/guard_auth.py) проверяет текущий TOTP при сбросе пароля и пароль при замене 2FA. Для гостевой замены 2FA по приглашению также проверяется приглашение. Оба сценария требуют подтверждения на устройстве до отправки письма. Решение привязано к операции, учётной записи и соединению. Первичная регистрация владельца сохраняет прежний порядок.
- **Почта.** [SmtpDelivery](../guard/guard_smtp.py) отправляет уже созданный код через SMTP с TLS на 465. [MailClient](../guard/guard_mail.py) остаётся вариантом для отдельного совместимого ретранслятора. Код не предоставляет полномочий самостоятельно.
- **Отмена.** `auth_cancel` завершает текущую процедуру, снимает локальный запрос и аннулирует незаконченные проверки. После обрыва канала доступ заново не присваивается по одному лишь cookie Guard. Прямой сайт Storage использует собственные веб-сеансы.
- **Таймеры.** Первичный запрос входа действует 60 секунд по умолчанию. Почтовый этап имеет свой срок до 600 секунд. Подтверждение на корпусе и настройка TOTP ограничены 300 секундами и остатком срока процедуры. Обычный сеанс действует до 8 часов, бездействие ограничено 30 минутами. Время контролирует `Channel.watchdog`.

## 04 Гости

```mermaid
flowchart TD
    Start["visit_ready или visit"] --> Gate{"Guests слушает запросы?"}
    Gate -->|Нет| Deny["Отказ и ограниченное уведомление"]
    Gate -->|Да| Check{"Нет другой заявки и пауза прошла?"}
    Check -->|Нет| Deny
    Check -->|Да| Kind{"Какой вход?"}
    Kind -->|Разовый| Free{"Разовый сеанс свободен?"}
    Free -->|Нет| Deny
    Free -->|Да| Duration["Выбрать 1–720 минут"]
    Duration --> Slide["Выбрать права на один сеанс"]
    Slide -->|Свайп| Visit["Один временный сеанс"]
    Slide -->|Отказ| Deny
    Kind -->|Регистрация| Reg["Одобрить регистрацию на LCD"]
    Reg -->|Разрешено| Mail["Проверка почты и настройка TOTP"]
    Reg -->|Отказ| Deny
    Mail --> First["Первый вход требует отдельного решения"]
    Regular["Вход зарегистрированного гостя"] --> Cred["Проверить пароль и TOTP"]
    Cred --> Auto{"Разрешён вход без свайпа?"}
    Auto -->|Нет| First
    First -->|Guests открыт и владелец согласен| Member["Сеанс конкретного аккаунта"]
    First -->|Отказ или тайм-аут| Deny
    Auto -->|Да| Member
```

[Visitors](../guard/guard_visits.py) хранит одну ожидающую заявку. Операция `listen` с локальной панели продлевает готовность на 1,6 секунды. `visit_ready` проверяет готовность, не занимая место. При создании заявки условия проверяются снова. Сервер выделяет до 50 секунд на ожидание решения. Если приложение закрыто, отказ не превращается в выдачу доступа при последующем открытии. Нужен новый запрос.

На экране NanoKVM откройте **Гости → Выбрать срок → Выбрать права**. Выберите «Просмотр», «Стандарт», «Все» или измените отдельные переключатели. Нажмите «Далее», сверьте код и срок, затем проведите вправо. Касание без свайпа возвращает к выбору. У разового гостя права действуют только на текущем соединении. Следующая заявка снова начинается со стандартных семи прав. «Все» включает 12 гостевых функций и сохраняет ограничения гостевой роли.

| Кто | Ключ в `Gateway.controllers` | Что произойдёт при следующем входе |
| --- | --- | --- |
| Владелец | `owner, 0` | Предыдущий сеанс владельца заменится после авторизации |
| Разовый гость | `visit, 0` | Второй разовый запрос отклоняется, пока место занято |
| Постоянный гость | `guest, user_id` | Заменяется только сеанс этого пользователя. Остальные продолжают работу |

[Права постоянного гостя](../guard/guest_policy.py) привязаны к пользователю и ревизии. Базовый набор включает мониторы, настройки видео и звука, клавиатуру, мышь, полноэкранный режим и сворачивание. Дополнительно доступны микрофон, питание, Wake-on-LAN, образы и чтение Storage. Редактирование прав, блокировка, восстановление и удаление обрабатываются отдельно. Блокировка сохраняет запись. Удаление освобождает учётную запись. Права кнопок не изолируют приложения на рабочем столе ПК.

## 05 Панель

```mermaid
flowchart LR
    Start["User APP → TID"] --> Desk["Desk.poll"]
    Desk -->|ожидание| Clock["Часы и число сеансов"]
    Clock -->|касание или колесо| Home["Главное меню"]
    Desk -->|новое событие| Notice["Уведомление"]
    Notice --> Home
    Home --> Guard["Guard"]
    Home --> Guests["Гости"]
    Home --> Sessions["Сеансы"]
    Home --> Log["Шкала журнала"]
    Guard --> Review["Решение на экране"]
    Guests --> Review
    Sessions --> Review
    Review -->|свайп| Socket["approval.sock"]
    Review -->|обычное касание| Back["Закрыть подтверждение"]
    Log -->|только чтение| History[("tid-events.sqlite")]
```

[Контроллер ввода](../guard/panel/apps/Guard/controls.py) читает энкодер и кнопку. [Драйвер панели](../guard/panel/apps/Guard/hardware.py) находит единственный `hyn_ts` по имени в sysfs и проверяет устройство перед чтением. При отсутствии сенсора или неоднозначности выбор по номеру не выполняется. Дисплей использует `/dev/fb0`. Логическое изображение 320 × 172 поворачивается перед выводом.

[Список сеансов](../guard/panel/apps/Guard/loop.py) запрашивает `sessions` с идентификатором и шагом. Перед отключением проверяется, что на дисплее ещё тот же сеанс. `disconnect` закрывает конкретный канал. При закрытии `Channel.close` снимает регистрацию, останавливает задачи проксирования и незавершённые процедуры. [Главное меню](../guard/panel/desk.py) получает число подключений и сведения о последнем входе.

[History](../guard/guard_history.py) пишет события Guard в SQLite. При очистке история ограничивается 50 000 основными и 5 000 второстепенными событиями. Журнал читают [Timeline](../guard/panel/apps/Guard/touch_ui.py) и канал владельца `/guard/history/{before}`. Это журнал событий Guard. Он не содержит видеозаписи рабочего стола и не является независимым неизменяемым аудитом всех вызовов MCP.

## 06 Канал

[Channel.dispatch](../guard/guard_gateway.py) разделяет один WebSocket на операции с разными `id`. Входящие запросы имеют фиксированные целевые сервисы. Путь браузера сам по себе не определяет сетевой адрес назначения.

```mermaid
flowchart TD
    W["WSS /guard/channel"] --> D["Channel.dispatch"]
    D -->|auth, enroll, visit| Auth["Локальная авторизация"]
    D -->|request, open, data| Check{"Канал авторизован и операция разрешена?"}
    Check -->|Нет| Deny["Ошибка или закрытие операции"]
    Check -->|request| Route{"Маршрут"}
    Route -->|/guard/history или accounts| Local["Локальная база"]
    Route -->|/guard/monitors| Mon["monitor_response → Windows"]
    Route -->|/exchange/api| Storage["map_request → Storage"]
    Route -->|/api| Native["proxy_http → Sipeed"]
    Check -->|open| WS["proxy_websocket"]
    WS -->|/api/ws| Keys["HID и маршрутизация мыши"]
    WS -->|H.264 или H.265 Direct| Video["Двоичные данные → декодер"]
    WS -->|WebRTC| Peer["Сигнализация → ICE и медиасоединение"]
    WS -->|MJPEG| Frames["proxy_mjpeg → кадры"]
```

| Операция | Сообщения и ограничения |
| --- | --- |
| Запрос | `request` содержит `id`, `method`, `path` и опциональное тело в Base64. `response` возвращает статус, выбранные заголовки и тело. Для GET и HEAD тело не принимается |
| Вложенный канал | `open → opened → data → closed`. Первые 4 байта двоичного сообщения кодируют номер операции в сетевом порядке. Остаток передаётся обработчику соответствующего канала |
| Потоковый ответ HTTP | `response_start`, двоичные блоки и `response_end`. Начальное окно 1 МиБ, предел 2 МиБ, блок до 64 КиБ. Клиент возвращает `credit` по мере обработки |
| Ограничения шлюза | До 8 вложенных WebSocket и 16 прочих операций с общим предохранителем 32. JSON до 2 МиБ, декодированное тело до 1280 КиБ, обычный ответ до 16 МиБ, нативный кадр до 12 МиБ |
| Завершение | `close` снимает отдельную операцию. `logout`, тайм-аут, отзыв или потеря канала завершают сеанс и связанные задачи |

**Видео.** WebRTC использует вложенный канал для сигнализации. Фактический маршрут медиа определяется ICE. `/guard/rtc/ice` доступен владельцу при наличии собственной настройки TURN. Установщик не создаёт TURN. Direct использует проксируемый поток. MJPEG разбирает multipart и проверяет длину каждого кадра. [Клиент рабочего стола](../guard/web/assets/desktop-DDd5J7BG.js) и [Direct worker](../guard/web/assets/direct.worker-KogqWYPf.js) поставлены в собранном виде.

## 07 Мониторы

```mermaid
sequenceDiagram
    participant UI as Меню мониторов
    participant G as Guard
    participant W as Windows Agent
    participant P as NanoKvmProjector
    participant HW as HDMI и USB
    UI->>G: GET /guard/monitors/topology
    G->>W: GET /topology через USB-сеть
    W->>W: Обновить список дисплеев и сверить EDID
    W-->>G: mode, monitors, revision, reason
    G-->>UI: Проверенный список выходов
    UI->>G: POST /guard/monitors/topology
    G->>W: POST /topology с mode и revision
    alt Раскладка успела измениться
        W-->>G: Вернуть актуальную конфигурацию
    else Выбран физический монитор
        W->>P: Show с прямоугольником источника
        P->>HW: Проекция на отдельный рабочий стол HDMI
    else Выбран выход самой KVM
        W->>P: Hide
    end
    HW-->>UI: Видео через выбранный режим Guard
    UI->>G: Абсолютный отчёт мыши
    G->>W: POST /input
    alt Агент принял координаты
        W->>W: Применить в области выбранного экрана
    else Агент недоступен
        G->>HW: Штатный USB HID
    end
```

1. [MonitorInventory.ps1](../windows/MonitorInventory.ps1) определяет выход по данным дисплеев. Если выход не распознан, возможен `hdmi_unidentified`. Если KVM дублирует другой экран, возможен `hdmi_duplicated`. Выбор вручную открывает [Choose-HDMI.cmd](../windows/Choose-HDMI.cmd).
2. [Агент](../windows/windows-monitor-agent.ps1) обновляет ревизию при смене конфигурации, не применяет устаревший выбор и пересоздаёт проекцию при необходимости. При обычном переключении [NanoKVM-Projector.cs](../windows/NanoKVM-Projector.cs) использует Windows Magnification API. Изображение источника выводится на расширенный HDMI-экран. Окна исходного рабочего стола остаются на своих местах.
3. [ProjectedPointer](../guard/guard_projection.py) принимает абсолютный отчёт из 7 байт, переводит диапазон 0…32767 в 0…65535 и объединяет последовательные перемещения. Смена состояния кнопок и колесо обрабатываются отдельно. При переполнении очереди из 24 событий запрашивается отпускание. Если агент недоступен, повторная попытка откладывается на секунду.
4. Клавиатура работает через штатный HID. Аппаратный ввод до входа в Windows доступен на физическом выходе KVM. Дополнительные мониторы зависят от интерактивного сеанса Windows и USB-сети.

## 08 Файлы

**Три независимых входа.** Веб-панель Guard использует [guard-bridge.js](../guard/exchange/guard-bridge.js) и [guard_storage.map_request](../guard/guard_storage.py). Отдельный сайт Storage использует собственную авторизацию и CSRF. Проводник Windows обращается к S3 через rclone и WinFsp. Очередь MCP описана отдельно ниже.

```mermaid
flowchart TD
    A["Guard /exchange/"] -->|WebSocket request| B["Проверка роли и пути"]
    B --> H["exchange_server.py"]
    Direct["Отдельный сайт Storage"] -->|HTTPS через прокси| H
    Win["Windows Explorer"] -->|rclone и WinFsp| S["exchange_s3.py"]
    S --> K["KVMNamespace"]
    H --> V["VolumeRegistry"]
    K --> V
    V -->|builtin| Local["TreeExchange"]
    V -.->|sd при наличии брокера| SD["SD provider"]
    V -->|host| Host["HostClient"]
    Host -->|HTTPS 28507| Bridge["HostBridge.cs"]
    Bridge --> Drives["Разрешённые диски Windows"]
    Local --> Temp["staging"]
    Temp -->|проверка SHA-256| Pub["published и metadata"]
```

**Права.** Для разового и зарегистрированного гостя с явно выданным `storage` разрешён ограниченный набор GET и HEAD для просмотра, предпросмотра и скачивания. Запись, корзина, настройки S3 и пакет сопряжения через этот путь недоступны. Владелец тоже не может выгрузить пакет сопряжения через туннель веб-панели Guard. Права самого рабочего стола Windows этим фильтром не ограничиваются.

```mermaid
stateDiagram-v2
    [*] --> receiving: begin
    receiving --> receiving: append с ожидаемым offset
    receiving --> verifying: commit
    verifying --> verified: длина и SHA-256 совпали
    verifying --> failed: ошибка проверки
    receiving --> cancelled: abort
    failed --> cancelled: abort
    verified --> committed: publish
    committed --> [*]
```

[Exchange](../storage/exchange_core.py) хранит смещение и состояние в SQLite. У уже начатой операции повторяется запрос состояния, затем передача продолжается с подтверждённого смещения. При запуске `recover` обрабатывает незавершённые состояния. [TreeExchange](../storage/exchange_tree.py) добавляет каталоги, операции над деревом и публикацию. Удаление в корзину, восстановление с именем назначения и окончательная очистка являются разными действиями.

- Guard ограничивает один блок загрузки 1 МиБ. Собственный HTTP-сервис Storage допускает блоки до 8 МиБ. Самостоятельная передача через MCP имеет отдельные лимиты.
- [Обмен с ПК](../storage/exchange_host.py) идёт с адреса KVM на выделенной USB-сети к [HostBridge](../windows/Storage/HostBridge.cs). Метаданные соединения и сертификат формируются при первой установке. Доступность томов зависит от работающего моста и разрешений пользователя Windows.
- [Брокер SD](../storage/exchange_sd_broker.py) поставляется исходным кодом и не включается мастером. Карта памяти не требуется для встроенного тома. Передача SD целиком в USB и работа с файлами на томе требуют отдельной координации.

## 09 MCP

```mermaid
sequenceDiagram
    participant Client as ChatGPT
    participant TC as tunnel-client
    participant M as MCPHandler
    participant Obs as FrameObserver
    participant K as Sipeed MCP
    participant HW as Локальный аппаратный процесс
    participant R as tid-web
    participant Win as Windows-агент
    Client->>TC: tools/list
    TC->>M: Unix socket, POST /api/mcp
    M->>K: Каталог устройства
    M-->>TC: Разрешённые имена с учётом профиля
    TC-->>Client: Каталог MCP
    Client->>TC: tools/call
    TC->>M: Запрос инструмента
    M->>M: Повторная проверка разрешения
    alt Наблюдение
        M->>Obs: Запрос свежего кадра
        Obs->>K: Захват HDMI
        K-->>Obs: Кадр и метаданные
        Obs-->>M: Проверенный JPEG
    else Штатный ввод
        M->>K: Разрешённая команда USB HID
    else ATX, расширенный HID или привод
        M->>HW: Локальный сокет разрешённого модуля
    else Отчёт Windows
        M->>M: Создать job_id и запустить сбор
        M-->>TC: pending, job_id
        TC-->>Client: Идентификатор задания
        M->>R: Unix socket, тип отчёта
        R->>Win: USB-сеть, состояние или дисплеи
        Win-->>R: Статус, список или кадр
        R-->>M: Ответ для задания
        Client->>TC: Прочитать результат по job_id
        TC->>M: Проверить сеанс и срок
    else Запрещено или модуль выключен
        M-->>TC: Отказ
    end
    M-->>TC: Результат или ошибка
    TC-->>Client: Ответ MCP
```

[Мастер](../install.sh) устанавливает мост в `/opt/tid-guard`. [tid](../tid) переключает процесс на отдельную учётную запись. [start.py](../server/start.py) сверяет сертификат, обращается к `https://127.0.0.1:443/api/mcp`, создаёт временный `mcp.sock` и запускает клиент туннеля. Параметр `--native-port` установщика полного комплекта относится к Guard. MCP по-прежнему ожидает 443.

| Ветка | Код | Граница |
| --- | --- | --- |
| Наблюдение | [FrameObserver](../server/nanokvm_observer.py), [захват](../server/nanokvm_observer_capture.py) | Хранится последний кадр. Применяются проверки свежести и ограничения размера. Это отдельный путь от видео веб-клиента |
| Ввод | [nanokvm_control.py](../server/nanokvm_control.py), [nanokvm_hid.py](../server/nanokvm_hid.py) | Блокировка USB берётся перед блокировкой рабочего стола |
| ATX и носители | [atx.py](../server/atx.py), [approve_iso.py](../server/approve_iso.py) | Отдельный процесс, сокет `/run/tid-guard-atx/power.sock`. Доступные операции зависят от явно включённых модулей |
| Файлы | [nanokvm_transfer.py](../server/nanokvm_transfer.py) | 512 активных имён, чтение частями до 48 КиБ. В режиме USB сервер HTTPS использует порт 28444, срок билета 180 секунд |
| Общая блокировка USB | [exchange_usb_guard.py](../storage/exchange_usb_guard.py) | В интегрированной установке Storage и MCP используют `/etc/tid-suite/usb.lock`. Передача берёт разделяемую блокировку, сброс требует исключительную |

### Отчёты Windows

При запуске с `--windows-read` [процесс MCP](../server/start.py) проверяет доступность [адаптера tid-web](../guard/guard_reader.py) запросом `ping`. Он проверяет только локальное соединение. Обе стороны сверяют UID собеседника через `SO_PEERCRED`. Адаптер переиспользует существующее соединение Guard с Windows по USB-сети.

| Запрос | Путь в Windows | Результат |
| --- | --- | --- |
| `pc_status` | `/console` | Синхронный ответ о состоянии консоли по [WTS](https://learn.microsoft.com/en-us/windows/win32/api/wtsapi32/ns-wtsapi32-wtsinfoex_level1_w) |
| `recovery_readiness` | `/console` | Тот же отчёт через очередь |
| `monitors` | `/list` | Список дисплеев с идентификаторами Windows |
| `monitor_capture` | `/console`, затем `/frame` | Только после статуса `unlocked`. JPEG до 768 КиБ, размер и SHA-256 |

[Очередь](../server/windows_read.py) держит до 16 записей в памяти процесса, из них до двух в работе. До завершения чтение возвращает `pending`. После завершения доступен отчёт или ошибка. Изображение выдаётся отдельно из памяти по тому же идентификатору и при совпадении авторизации моста и `Mcp-Session-Id`. Если транспорт не передаёт этот заголовок, задания с одной авторизацией имеют общую область видимости. Через 90 секунд с момента создания запись истекает. Перезапуск моста очищает очередь.

В [каталоге](TOOLS.md) есть 41 из 45 имён авторского плагина. Четыре частные операции в сборку не входят. Доступность остальных зависит от выбранного профиля, служб и оборудования.

## 10 Проверки

| Симптом | С чего начать | Где искать причину |
| --- | --- | --- |
| Страница загружена, кнопка подключения остаётся неактивной | Проверить переход от WebSocket к `hello` | Host, Origin, прокси WSS, `Gateway.websocket` |
| Пользователь вошёл, видеопотока нет | Сравнить штатный HDMI и Direct | Нативная авторизация Sipeed, TLS, выбранный кодек и отдельное наличие TURN |
| Гость получает отказ | Открыть «Гости» на дисплее, посмотреть занятые места | `Visitors.live`, ожидающая заявка, состояние аккаунта |
| Доступен только HDMI | Проверить USB-адаптер, состояние агента и `reason` | Ревизия топологии, идентификация HDMI, расширенный рабочий стол |
| Нет дисков ПК, встроенный том доступен | Проверить состояние Windows-моста и разрешённые диски | `HostConnections`, USB-сеть, идентичность сопряжённого ПК |
| Файл не публикуется | Сверить смещение, резерв места и хеш | `Exchange.status`, `commit`, блокировка USB |
| У владельца пропал веб-сеанс | Сверить время и причину в журнале | Замена сеанса того же пользователя, отзыв, обрыв, тайм-аут |

[CI](../.github/workflows/check.yml) запускает тесты протокола и файлов, сборку Windows, [проверки Guard](../guard/check.py), [тест дисплея](../guard/panel/test_panel.py) и [чистый запуск служб](../tools/smoke.py). В последнем тесте создаются временные конфигурации и новая пара Windows, запускаются три локальные службы и проверяются статические файлы и приветствие WebSocket. Тест не обращается к живой KVM, почтовому ящику или домашнему ПК.

**Приёмка на оборудовании** требует отдельной проверки HDMI, HID, дисплея, OTP-письма, полного входа, отказа, отзыва, сопряжения Windows, USB-передачи, проекции и повторного старта после перезагрузки. Успешная сборка не заменяет эти измерения.
