# Карта модулей Proficentr Desktop

[Правила сопровождения и сохранности документов](development.md#сопровождение-модулей-и-сохранность-документов)

Запуск проходит через `run_proficentr.py`, `src/proficentr/__main__.py` и `services.py`.
Ниже пути указаны относительно `src/proficentr` без расширения `.py`.
Последний столбец задаёт имена файлов `tests/test_<имя>.py`.
Схемой SQLite и миграциями владеет `database`. Владельцы записей указаны по строкам.
Страницы Qt вызывают операции репозиториев. Проверки предметной области остаются вне Qt.

| Задача и вход | Где искать причину и зависимости | Основные таблицы | Адресные тесты |
|---|---|---|---|
| Главная и переходы | `ui/main_window` связывает сигналы разделов. `ui/dashboard_page` показывает сводку из `dashboard` | Только чтение реестров | ui, dashboard |
| Слушатели | `ui/students_page`, `ui/student_dialog` → `students` для проверки полей, `student_repository` для поиска и дублей | students | students, students_ui |
| Организации-заказчики | `ui/counterparties_page`, `ui/counterparty_dialog` → `counterparties`, `counterparty_repository`. Реквизиты исполнителя находятся в настройках | counterparties | counterparties, counterparties_ui |
| Программы | `ui/programs_page`, `ui/program_dialog` → `programs`, `program_repository`. Проверять приказ, вид, редакцию и срок на дату начала через training_repository и enrollment_order_repository. Файлы входят в резервную копию | programs, program_revisions, program_files | programs, programs_ui, program_revisions, rc_lifecycle |
| Группы и индивидуальное обучение | `ui/groups_page`, `ui/training_dialogs` → `trainings`, `training_repository`. Состав связан со слушателями, данные программы берутся из снимка | training_groups, trainings | trainings, trainings_ui |
| Приём | `ui/admission_page` → `admission`, `admission_checklist`. Для корпоративного листа проверить связку договора и обучения в `ui/working_templates_page`. При пропусках проверить условия и версию правила. Связанные черновики и зарегистрированные документы открываются через `ui/document_requirements_dialog`. Обзор комплекта использует `document_workflow` и `document_requirements` | admission_* | admission, admission_ui, document_requirements, p054 |
| Документы → договоры | `ui/contracts_page` → `contracts`, `contract_repository`. Проверять заказчика, состав обучений и снимок | contracts, contract_trainings, contract_sequences | contracts, contracts_ui, n04_contracts |
| Зачисление и пакет копий | `ui/enrollment_orders_page` → `enrollment_orders`, `enrollment_order_repository`. Пакет собирает `prepare_package`. Зачисление зависит от оснований приёма и подтверждения подписания | enrollment_orders, enrollment_order_trainings, enrollment_order_sequences, training_enrollments | enrollment_orders, enrollment_orders_ui |
| Аттестация | `ui/attestations_page` → `attestations`, `attestation_repository`. Проверять зачисление и результаты ДПО или ПО | attestation_protocols, attestation_results, attestation_sequences | attestations, attestations_ui, n04_assessment |
| Завершение | `ui/completion_orders_page` → `completion_orders`, `completion_repository`. Проверять подтверждённый результат и приказ | completion_orders, completion_order_trainings, completion_sequences, training_completions | completion_orders, completion_orders_ui |
| Выпуск, приложения и передача | `ui/issued_documents_page`, `ui/issuance_evidence_dialogs` → `issued_documents`, `issued_repository`, `issuance_requirements`, `document_supplements`, `document_delivery`. Проверять основание завершения и подтверждения образования | issued_documents, issued_sequences, dpo_education_confirmations, issued_document_supplements, document_transfers, transfer_evidence | issued_documents_ui, n04_issuance, document_supplements |
| Генерация DOCX и шаблоны | `ui/templates_page`, `ui/working_templates_page` → `document_templates`, `working_library`. Импорт N03 через `approved_documents`. Проверять привязку версии, поля в `docx_context` и обработку в `docx_engine` | document_templates, working_template_events, working_template_generations, template_supplements | docx_templates, working_library, approved_documents |
| Нормативные акты | `ui/regulatory_page` → `regulatory_documents`. Различать готовность редакции и введение в действие | regulatory_documents, regulatory_versions, regulatory_links, regulatory_status_events | regulatory_documents, regulatory_ui, n04_document_lifecycle |
| ФИС ФРДО | `ui/frdo_preparation_page` → `frdo_preparation`, `frdo_profiles`, `frdo_validation`. Проверять дату и категорию выпуска. Официальные XLSX подключает `ui/frdo_page` через `frdo_templates`. Повторы и сравнение исправлений ведёт `frdo_export`, историю и ответы — `frdo_submission` и `ui/frdo_submission_dialog` | frdo_templates, frdo_training_details, frdo_change_history, frdo_packages, frdo_package_documents, frdo_submission_events | frdo_preparation_ui, frdo_validation, frdo_export, frdo_submission, p054 |
| Хранилище и запуск | `services` → `settings`, `storage`, `database`. При ошибках открытия проверить каталог, резервирование и версию схемы | schema_migrations | storage, database, n04_migration |
| Вход, роли, исправления | `__main__` → `database.Database.access`, `access`, `ui/security`. Проверять роль, ревизию сеанса, причину и временные триггеры аудита | accounts, audit_events | p06, p06_history |
| Копии и восстановление | `ui/security` → `backups` → `storage.backup_database`. Проверять блокировку `instance`, манифест, SHA-256, версию схемы и идентификатор хранилища | storage_identity, backup_policy | p06, storage, database |
| Обновления | `ui/about_page` → `updates` → `updater`, `run_updater.py`. Проверять подпись, разрешение, пробный запуск, ответ нового процесса | update_permits | updates, updates_ui, p06 |
| Настройки и администрирование | `ui/settings_page` объединяет перенос, правила приёма и реестры форм. `ui/training_center_page` → `organization`. `ui/about_page` → `updates`, `updater` | training_center, путь хранится в конфигурации | settings, training_center_ui, updates_ui |

Порядок доступа и восстановления описан в [руководстве администратора](administrator.md).

При расхождении архивного документа с карточкой сначала проверяйте снимок и версию на дату регистрации.
При отсутствии формы сообщите её вид и этап. Сохраняйте оригиналы, идентификаторы, версии и SHA-256.
Порядок работы описан в [шаблонах](templates.md), [приёме](admission.md), [выдаче](issuance.md) и [ФРДО](frdo.md).

Сценарии кандидата описаны в [чек-листе](acceptance.md). Проверки Windows находятся в .github/workflows/windows.yml, scripts/windows_update_smoke.py и scripts/windows_update_faults.py. Инъекция отказов используется только во временной сборке проверочного помощника.
