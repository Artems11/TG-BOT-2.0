# Alpha 0.3.1
Replace bot.py and index.html; keep bank.json, static and requirements.txt. Back up DATA_DIR including alpha.sqlite and PDFs. PORT=3000, BOT_TOKEN, ADMIN_IDS, WEBAPP_URL unchanged. New tables/columns migrate on startup. /start and /web use the new version.
Students: create test profiles, choose weekdays/time and create weekly series until configured end date. Journal: select lesson, edit or complete with optional PDF and homework. Student preview via Students. Archive has search/sorting. Finance sums completed lessons, excluding test profiles. Default deadline is seven days from assignment, Moscow time. Existing homework without deadlines remains unchanged. Real invitations require a Telegram account not already registered with this bot. Test profiles do not send PDF to Telegram. Python execution not included. No live Telegram deployment test performed.

## Журнал занятий

В журнале строки сгруппированы по дням недели, а столбцы соответствуют неделям.
Переключайте месяц и учебный год, переходите к текущей неделе кнопкой
«Сегодня» и фильтруйте таблицу по ученику или статусу.

Нажмите на занятие, чтобы открыть его карточку. Пустая ячейка с «+» подставит
ученика, дату, время, длительность и стоимость из строки. Для регулярного
занятия укажите дату окончания серии. Стрелки перемещают фокус между
ячейками, Enter открывает карточку, Escape её закрывает.

«Скачать CSV» выгружает занятия за выбранный период с учётом фильтров.
Файл использует UTF-8 с BOM и разделитель «;». Суммы в журнале относятся
к проведённым занятиям в текущей выборке. Раздел «Финансы» учитывает
своё существующее правило об исключении тестовых учеников.

Для обновления действующей установки сохраните резервную копию DATA_DIR
и замените index.html. Вход через Telegram и база SQLite используются как
в исходной версии. Книга расписания Excel служит примером для интерфейса.

## Кабинеты учеников и преподавателя

В разделе «Ученики» добавьте профиль и выберите нужные дни недели.
У каждого выбранного дня появится поле времени. В карточке существующей
серии меняются день, время, длительность и стоимость. Изменение и удаление
серии применяются к будущим запланированным урокам. Ученик видит занятия,
темы и домашние задания в календаре на неделю.

При назначении домашки можно добавить файл до 10 МБ. Ученик может сдать
и заменить один файл ответа. Преподаватель скачивает ответ в архиве
выбранного ученика.

Для полного сброса откройте «Настройки → Удалить всех учеников» и введите
запрашиваемую фразу. Эта операция очищает список учеников и учебные записи,
включая расписание, архив и начисления, сохраняя профили преподавателей.
Перед удалением создаётся снимок базы в DATA_DIR/backups. PDF на диске
сохраняются для возможности восстановления из снимка.

Для обновления до 0.4.0 разверните эту версию целиком. Новые поля и таблицы
добавляются при запуске. Сброс базы запускается преподавателем вручную.
