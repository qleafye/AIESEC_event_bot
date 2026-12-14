"""Phase 19: единственная точка регистрации роутеров Mini App — `ALL_ROUTERS`.

Последующие планы фазы добавляют свой модуль в список и дописывают строки в таблицу ниже.

Контракт HTTP-API (план 19-01; реализуется планами 19-01..19-07)
─────────────────────────────────────────────────────────────────
Открытые (без auth):
  GET  /app/health                 -> 200 {"status": "ok"} | 503 {"status": "migrating"}
                                    (читает PRAGMA user_version; жив и при выключенном тумблере)
  GET  /app                        -> HTML-оболочка       (план 19-02)
  GET  /app/theme.css              -> акцент из реестра   (план 19-02)
  GET  /app/static/*               -> статика             (план 19-02)

Защищённые (dependency `principal`), префикс /app/api:
  GET  /app/api/me                 -> {telegram_id, via, caps[], city, is_delegate, is_staff,
                                       sections{}, accent, event_name, logo_file_id, bot_username,
                                       form_status: none|draft|pending|approved|rejected,
                                       form_status_label, form_access, form_first}
                                       form_first — дом приложения = экран анкеты (D-24)
  Делегат (план 19-03, все — `delegate_gate` + `require_section`):
  GET  /app/api/tasks?offset&limit   -> {items[{id,title,category,category_label,coins,deadline_at,
                                       deadline_short,has_deadline,deadline_text,status,attempt,
                                       overdue}], total, limit, offset}
                                       status: new|pending|approved|rejected; limit <= 50, дефолт 25
                                       has_deadline/deadline_text (план 32-14, D-27): у задания
                                       без срока — `false`/«без срока» (реестр), не служебная
                                       метка «конца времён»; метка наружу не отдаётся никогда,
                                       ставится только из бота
  GET  /app/api/tasks/{id}         -> задание + card_text, proof_hint, photo_file_id, status,
                                       attempt, can_submit; 404 {"reason":"task_not_found"} и для архивных
  GET  /app/api/profile            -> {full_name, username, fields[{key,label,value}], status,
                                       status_label, payment_status, payment_status_label,
                                       payment_next_step,
                                       edit_deeplink, edit_hint}
  GET  /app/api/coins/balance      -> {balance, rank|null, participants}
  GET  /app/api/coins/history?offset&limit -> {items[{delta,reason,source,source_label,created_at}],
                                       total, limit, offset}
  GET  /app/api/leaderboard?limit  -> {items[{rank,name,balance,is_me}], me{rank,balance}, total}; limit <= 50
  Делегат (план 23.1-03, UI-REDESIGN-02): готовые тексты и факты плиты хаба, 0 форматирования
  на клиенте — {done}/{total}/{days} подставлены сервером:
  GET  /app/api/hub                -> {balance_eyebrow, balance_unit, next_eyebrow,
                                       sections_eyebrow, tasks_fact|null, days_fact|null,
                                       event_dates|null, event_place|null}
  Делегат (план 19-04):
  POST /app/api/submissions {task_id, parts[{kind, content, part_token?, caption?}]}
                                   -> {submission_id, accepted_text}; `delegate_gate` + section tasks
                                       kind: photo|document (part_token обязателен) | text|link
                                       400 {"reason":"empty"|"too_many_parts"|"bad_part"}
                                       403 {"reason":"bad_part_token"}; 404 task_not_found
                                       409 {"reason":"already_submitted"|"resubmit_limit"}
  Общий (план 19-04): dependency `upload_actor` (одобренный делегат ИЛИ moderate_game), без section:
  GET  /app/api/uploads/limits     -> {max_bytes, photo_max_bytes, max_parts, max_text, too_large_text, empty_hint}
  POST /app/api/uploads  multipart `file` -> {kind: photo|document, content: file_id, part_token}
                                       413 too_large (> 20 МБ); 502 {"reason":"telegram_unavailable"}
                                       каждый ответ изнутри маршрута — заголовок `X-Upload-Ref` (12 hex)
  POST /app/api/uploads/timing  JSON {ref, client_ms, status, target, size} -> 204 (строка лога uploads.client)
  GET  /app/api/file/{file_id}     -> байты файла (прокси getFile; `principal`; владелец части ИЛИ
                                       moderate_game в пределах города ИЛИ обложка/лого); 403/404
  Менеджер (план 19-05, `require_cap("moderate_game")` + section review):
  GET  /app/api/review/next?offset  -> {submission{id,task_id,user_id,submitted_at},
                                       task{id,title,text,category,category_label,coins,proof_label,deadline_at},
                                       delegate{name,username,city}, parts[{kind,content,caption}],
                                       attempt{k,n}|null, after_deadline, archived_task,
                                       remaining, offset, position}
                                       либо {empty: true, remaining, offset}; «⏭» = offset+1 на клиенте
  POST /app/api/review/{sid}/approve {coins?} -> {ok: true, status, coins} | {ok: false, reason: "already"}
                                       coins: 1..100000, дефолт task.coins; 400 bad_coins; 404 not_found
                                       403 {"reason":"out_of_scope","text"} — сдача из чужого города
  POST /app/api/review/{sid}/reject {reason} -> {ok: true, status} | {ok: false, reason: "already"}
                                       400 reason_required (причина обязательна); монет не начисляет
  GET  /app/api/stats/game         -> {participants, submissions{pending,approved,rejected},
                                       by_category[{code,label,count}]} — только агрегаты, без ПД;
                                       `moderate_game` + section stats; числа = get_game_stats()
  Менеджер (план 23-04, APP-TINDER-02, `require_cap("moderate_reg")` + section applications;
  городской скоуп на очереди и на каждой мутации — 403 {"reason":"out_of_scope","text"}):
  GET  /app/api/applications/next?offset&track&changed -> {application{telegram_id,full_name,
                                       username,city,registered_at}, avatar{url|null,initials},
                                       badges[{kind,text}], main_fields[{label,value}],
                                       extra_fields[{label,value}], resume{kind:file|text|none,
                                       url|text}, history[], remaining, position, offset,
                                       filters{reject_templates[],chips{all,changed}}}
                                       либо {empty: true, remaining, offset, empty_text}
                                       track: full|party|short (неизвестное — без фильтра);
                                       changed: "1"|"true" — только изменённые/повторные
  POST /app/api/applications/{tid}/approve -> {ok: true, decision_id, undo_seconds: 5}
                                       | {ok: false, reason: "already"}; эффекты (приветствие/
                                       лист) откладываются на undo_seconds (D-06), не отправляются
                                       синхронно с ответом
  POST /app/api/applications/{tid}/reject {reason?} -> тот же контракт, что approve; причина
                                       необязательна (D-05), обрезается по лимиту шторки
  POST /app/api/applications/undo {decision_id} -> {ok: true} | {ok: false, reason: "too_late"}
                                       404 {"reason":"not_found"} — чужой/неизвестный decision_id
  POST /app/api/applications/approve_all {city} -> {ok: true, count} | {ok: false, reason: "already"}
                                       400 {"reason":"city_required","text"} — город не передан
                                       403 {"reason":"city_mismatch","text"} — не совпадает с
                                       привязкой менеджера (веб-аналог CR-02 appr_all_yes бота);
                                       отмены нет (D-07), эффекты ставятся в outbox сразу
  Менеджер (quick 260904-2cj, `require_cap("moderate_reg")` + section questions; городской
  скоуп — вопрос ДЕЛЕГАТА против привязки менеджера, как у applications/review):
  GET  /app/api/questions?status&offset&limit -> {items[{id,user_id,name,username,city,
                                       asked_at,question_text,status,status_label,stuck,
                                       answered_by_name,answered_at,answer_text,can_answer,
                                       can_add_to_faq}],
                                       total, counts{all,new,in_work,answered},
                                       filters[{key,label,count}], offset, limit,
                                       empty_text, answer_button, sent_toast,
                                       to_faq_button, to_faq_saved_toast}
                                       can_add_to_faq — только для отвеченных строк (quick
                                       260906-8uq, задача 6, кнопка «В FAQ»)
                                       status: new|in_work|answered (неизвестное — без фильтра,
                                       не 400); limit <= 50, дефолт 20
  POST /app/api/questions/{qid}/answer {text} -> {ok: true, status: "answered"}
                                       | {ok: false, reason: "already", by}
                                       | {ok: false, reason: "delivery_failed", "text"}
                                       400 {"reason":"empty_text"|"too_long","text"} — до
                                       обращения к Bot API; 404 not_found; захват атомарный
                                       (claim_question), делегату уходит обычный текст (без
                                       parse_mode); уведомление остальных moderate_reg
                                       («кто ответил») из веба не шлётся (aiogram-путь бота)
  Делегат (quick 260906-8uq, задача 5, `delegate_gate` + section faq; правило видимости —
  services.forum.faq.apply_city_overrides, то же самое, что читает бот):
  GET  /app/api/faq                -> {items[{id,question,answer}], empty_text}
                                       городской пункт перекрывает общий с тем же нормализо-
                                       ванным вопросом; выключенные пункты и чужой город никогда
                                       не попадают в ответ
  Менеджер (quick 260906-8uq, задача 6, `require_cap("moderate_reg")` + section questions —
  кнопка «В FAQ» живёт на экране журнала вопросов, не заводит отдельного раздела):
  POST /app/api/faq {question, answer} -> {ok: true, id} | {ok: false, reason: "already", id}
                                       город — Principal.city (привязка менеджера), пусто ->
                                       общий пункт; 400 {"reason":"empty"|"too_long","text"}
  Менеджер (quick 260906-nxp, `require_cap("moderate_reg")` + section faq — тот же чекбокс,
  что у делегатского GET /app/api/faq выше, второго раздела не заводится; городской скоуп на
  чтении и на КАЖДОЙ мутации — 403 {"reason":"out_of_scope","text"}; город пункта ВСЕГДА из
  Principal.city, тело мутаций несёт только "all"/"mine"):
  GET  /app/api/admin/faq?offset&limit -> {items[{id,number,question,answer,city_badge,
                                       is_general,enabled,status_text,toggle_label,
                                       city_toggle_label,delete_confirm_text,can_move_up,
                                       can_move_down}], total, offset, limit, empty_text,
                                       city_choice, bound_city_label, city_hint, question_max,
                                       answer_max}; limit <= 50
  POST /app/api/admin/faq {question, answer} -> {ok: true, id, item} | {ok: false,
                                       reason: "already", id}; 400 empty/too_long
  PATCH /app/api/admin/faq/{id} {question|answer|enabled|city: "all"|"mine"} -> {ok, field,
                                       item}; РОВНО одно поле — 400 one_field/empty/too_long/
                                       bad_city/no_city_binding (все с text); 403 out_of_scope;
                                       404 not_found
  POST /app/api/admin/faq/{id}/move {direction: "up"|"down"} -> {ok: true, moved: bool}
                                       moved=false — пункт уже с краю, не ошибка; 400
                                       bad_direction; 403 out_of_scope; 404 not_found
  DELETE /app/api/admin/faq/{id}   -> {ok: true, deleted: true}; 403 out_of_scope; 404
                                       not_found; без серверного «подтверждения» — это шаг
                                       интерфейса (как «Начислить» в admin_coins)
  Менеджер (план 19-06, `require_cap("moderate_game")` + section admin_tasks; городской скоуп
  на чтении и на каждой мутации — 403 {"reason":"out_of_scope","text"}):
  GET  /app/api/admin/tasks/options -> {categories[{code,label}], proof_types[{code,label}],
                                       deadline_presets[{code,label}], deadline_example, cities[{code,label}],
                                       city_choice, bound_city_label, title_max, text_max}
  GET  /app/api/admin/tasks?archived=0|1&offset&limit -> {items[{id,number,title,category,category_label,
                                       coins,deadline_at,deadline_short,has_deadline,deadline_display,
                                       overdue,archived,pending,approved,has_photo}], total, active_count,
                                       archived_count, archived, offset, limit, empty_text}; limit <= 50
  GET  /app/api/admin/tasks/{id}   -> карточка: все поля + category_label, proof_label, city_label,
                                       deadline_display, has_deadline, card_text (render_task_card_text),
                                       photo_file_id, submissions_count, can_delete, cannot_delete_text;
                                       404 not_found
                                       has_deadline/deadline_display (план 32-14, D-27): без срока —
                                       `false`/«без срока» словами (`game_labels.task_deadline_admin`),
                                       не «31.12.9999 23:59»; хранимую метку «конца времён» PATCH
                                       поставить нельзя — эта фаза новых значений не добавляет (D-36)
  PATCH /app/api/admin/tasks/{id} {title | text | coins | deadline_at | photo_file_id(+part_token)
                                       | remove_photo: true} -> {ok, field, task}; РОВНО одно поле
                                       400 one_field/title_empty/text_empty/bad_coins/bad_deadline/
                                       deadline_past/not_a_photo (все с `text`); 403 bad_part_token
                                       deadline_at: пресет today|plus3|plus7 ИЛИ ДД.ММ.ГГГГ ЧЧ:ММ
  POST /app/api/admin/tasks {title, text, category, coins, proof_types[], deadline_at, event_city?,
                                       photo_file_id?, part_token?} -> 201 {ok, id, task}
                                       400 bad_category/bad_proof_type/bad_city (+ поля выше)
                                       привязанный менеджер: event_city игнорируется, ставится его город
  POST /app/api/admin/tasks/{id}/archive | /unarchive -> {ok, changed, archived}
  DELETE /app/api/admin/tasks/{id}  -> {ok, deleted}; 409 {"reason":"has_submissions","text"}
  Каждая мутация -> outbox task_changed {task_id}.
  Менеджер (план 19-07, `require_cap("moderate_game")` + section coins; городской скоуп на
  поиске и начислении — 403 {"reason":"out_of_scope","text"}):
  GET  /app/api/admin/users/search?q= -> [{telegram_id, name, username, city, balance}]; q < 2 символов
                                       -> []; «@username» — точно, число — telegram_id, иначе часть
                                       имени (<= 20); ПД (телефон, e-mail, вуз) не отдаются
  POST /app/api/admin/coins {user_id, delta, reason} -> {ok, user_id, name, delta, balance}
                                       delta != 0, |delta| <= 100000 (400 bad_delta); reason обязателен
                                       (400 reason_required); 404 not_found; add_coins(source="manual",
                                       changed_by=менеджер) + outbox coins_manual {user_id, delta}
  GET  /app/api/admin/coins?offset&limit -> {items[{id,when,user_id,recipient,delta,reason,changed_by,
                                       changed_by_name,source_label}], total, offset, limit, empty_text};
                                       только source='manual', limit <= 50
  GET  /app/api/admin/coins/presets -> {presets[int], delta_max, reason_max} — из
                                       coins_manual_amount_presets, мусор отброшен, пусто -> дефолт
  Менеджер (план 19-07, `require_cap("settings")` + section settings):
  GET  /app/api/admin/settings     -> [{key, label, value, group_label}] — ТОЛЬКО белый
                                       список EDITABLE_KEYS (все on/off-тумблеры miniapp_* и группы game
                                       из SETTINGS_SCHEMA); key — идентификатор для POST, человеку не
                                       показывается
  POST /app/api/admin/settings {key, value} -> тот же список после записи
                                       403 {"reason":"not_editable"} — ключ вне белого списка
                                       400 {"reason":"bad_value","text"} — value не "on"/"off"
  Делегат (план 21-10, FORM-SYNC-03/04/05): dependency `form_gate` (НЕ `delegate_gate` —
  незарегистрированный/pending/rejected с черновиком kind='new' обязан пройти) + section "form":
  GET  /app/api/reg/draft          -> {exists, kind: new|edit, step, version,
                                       pre[consent:key|city_fork|party_fork], steps[{key, column,
                                       columns[] (набор колонок-компаньонов шага, quick
                                       260911-2kb — для resume три колонки сразу, у остальных
                                       шагов одна), values{column:value} (снимок ВСЕХ колонок
                                       набора), type, label, prompt, options, other_allowed,
                                       skip_allowed (bool), skip_label|null (подпись кнопки
                                       «Пропустить» — теперь публикуется у ЛЮБОГО необязательного
                                       шага, не только у mini_portfolio), required, max_len,
                                       prior{value,display}|null, value, value_source:
                                       answer|prior|null, display|null (человекочитаемая подпись
                                       уже сохранённого значения, когда основная колонка пуста —
                                       например имя файла резюме; сырой file_id сюда не попадает,
                                       quick 260911-2kb)}], progress{done,total},
                                       closed, closed_text|null, prior_badge_text|null}
                                       сохранённое резюме видно через values/display (квик
                                       260912-l53: мёртвый отдельный булев has_prior_resume из
                                       контракта убран — сырой file_id всё так же не публикуется,
                                       _OPAQUE_COLUMNS)
  PATCH /app/api/reg/draft {version, answers:{column: value|null|{"other":text}}, step?,
                            event_city?, participant_type?, clear:[step_key]?}
                                       — выбор из пикеров pre-flow
                                       (pre_items[{type:city_fork|party_fork, field, text,
                                       options[{code,label}], value}]); те же валидаторы, что
                                       у тапа по развилке в боте
                                       clear[step_key] (квик 260912-l53) — очистить шаг
                                       целиком: сервер обнуляет ВЕСЬ набор колонок шага
                                       (`columns_for_step`), клиент имён колонок не знает;
                                       отдельное поле, не value=null в answers — null уже
                                       значит «Пропустить» у необязательных шагов, а у
                                       обязательного пустой ответ обязан ловить валидацию
                                       409 {"reason":"already_set","field"} — город/трек уже
                                       зафиксирован (deep-link) или kind=edit (D-13)
                                    -> тот же ответ GET + conflicts[column] (колонки, изменённые
                                       из чата после `version` клиента); value=null — «Пропустить»
                                       400 {"reason":"bad_field","field"} — колонка вне allowlist
                                       400 {"reason":"invalid","errors":{column:text}} — тот же
                                       текст ошибки, что у бота (T-21-05)
                                       403 {"reason":"registration_closed","text"} — только для
                                       kind=new (правка одобренной работает и при закрытой
                                       регистрации, D-11)
  POST /app/api/reg/consent/{key}  -> {ok, key}; идемпотентно; 400 {"reason":"bad_key"}
  POST /app/api/reg/draft/submit   -> {mode: new|edit, status, heading, body|null}
                                       409 {"reason":"consent_required","keys","text"} — без
                                       подписанных обязательных согласий (D-23, серверный гейт)
                                       409 {"reason":"already_submitting"} — claim занят (T-21-02)
                                       ставит ровно одно событие outbox reg_finalized|reg_edited,
                                       мгновенный ответ делегату в чат — telegram_api.send_message
  Резюме (план 21-10, D-05) — тот же `upload_actor`, третий сценарий «есть черновик»:
  POST /app/api/uploads?target=resume  multipart `file` (.pdf/.docx, ≤10 МБ) -> {file_id, filename}
                                       400 {"reason":"bad_type","text"} — не PDF/DOCX
                                       413 {"reason":"too_large","text"} — больше 10 МБ
                                       404 {"reason":"no_draft"} — черновика ещё нет
                                       ставит outbox reg_resume_upload {telegram_id,file_id,filename}
  Менеджер (Phase 12, FORUM-CHECKIN.md, D-08/D-12/D-13, `require_cap("checkin")` + section
  checkin; городской скоуп на /stats — как у прочих менеджерских ручек Mini App, `Principal.city`,
  НЕ бот-овский `admin_selected_city`; /scan и /manual город делегата против привязки НЕ сверяют,
  см. докстринг `miniapp/routers/checkin.py`):
  POST /app/api/checkin/scan {payload, point?} -> {status: new|duplicate|denied|not_found|
                                       foreign_event, reason_text|null, full_name|null, city|null,
                                       university?, username?, scanned_at?}
                                       point по умолчанию — «Вход» (services.forum.checkin.ENTRY_POINT)
  POST /app/api/checkin/manual {telegram_id, point?} -> тот же контракт, что /scan (без QR —
                                       после поиска по фамилии, D-11/D-12)
  POST /app/api/checkin/enroll {telegram_id, session_id} -> {status, message} — волонтёр записывает
                                       делегата на сессию (checkin_enroll.py)
  GET  /app/api/checkin/search?q=  -> {items[{telegram_id,full_name,city,university,username,
                                       eligible,reason_text|null}]} — одобренные текущего сезона
                                       (eligible) первыми; q короче 2 не отфильтровывается — тот
                                       же сервис, что и остальной поиск по фамилии в проекте
  GET  /app/api/checkin/stats      -> {arrived, approved, cities: null|[{code,label,arrived,
                                       approved}]} — задача A2, та же разбивка, что у бота
  Делегат (D-29, FORUM-CHECKIN.md «Решения владельца 24.09» — плитка «📅 Программа», без
  своего раздела-чекбокса, `delegate_gate` only, видимость плитки решают ДАННЫЕ, не тумблер):
  GET  /app/api/program            -> {view: "table"|"photo",
                                       photo_url: "/app/api/file/{id}"|null,
                                       days[{day,label,slots[{start_time,end_time,now,next,
                                       sessions[{id,title,speaker,hall_name,start_time,
                                       end_time}]}]}], empty_text|null}
                                       view/фото резолвятся services.forum.program (общая точка
                                       правды с чат-кнопкой и гейтом кнопки меню бота)
  Менеджер (редактор правил автоотказа; право «Настройки» и одноимённый раздел;
  город и слепок считает services.applications.reject_rules_editor, роутер город не сравнивает):
  GET  /app/api/admin/reject-rules?city&offset&limit -> {items[RuleView, у общего правила
                                       без права правки ещё locked_text], total, offset, limit,
                                       empty_text, hint, master{enabled, can_toggle, status_text},
                                       can_toggle_master, cities[{code,label}], paused_count}
                                       порядок: пауза, включено, выключено, затем по имени;
                                       ?city= только у руководителя без привязки; limit по умолчанию 100
  GET  /app/api/admin/reject-rules/catalog?city&tracks= -> вопросы, заготовки, города, треки
  GET  /app/api/admin/reject-rules/{id} -> {rule}; 404 not_found; 403 out_of_scope
  POST /app/api/admin/reject-rules {draft|preset, city} -> {ok, rule}; правило всегда выключено
                                       400 invalid — пустой черновик, пустые треки, чужое действие,
                                       вариант не из анкеты
  PUT  /app/api/admin/reject-rules/{id} {правило, base_rev} -> {ok, rule}
                                       | 409 {reason:"stale", text, rule} | 400 invalid
                                       | 403 out_of_scope | 404 not_found
  POST /app/api/admin/reject-rules/preview -> {matched, total, text, too_wide, forum_date_missing}
                                       ничего не пишет
  POST /app/api/admin/reject-rules/{id}/enable {confirm, base_rev}
                                       -> {needs_confirm} | {ok, rule} | 400 invalid | 409 | 403 | 404
  POST /app/api/admin/reject-rules/{id}/disable {base_rev} -> {ok, rule}
  POST /app/api/admin/reject-rules/{id}/copy {city} -> {ok, rule}; имя кончается на « (копия)»,
                                       правило выключено; чужой город — 403 out_of_scope
  DELETE /app/api/admin/reject-rules/{id}?confirm=0|1
                                       -> {needs_confirm:{text, rejected_so_far, enabled,
                                       can_disable_instead}} | {ok}
  POST /app/api/admin/reject-rules/master {enabled, confirm}
                                       -> {needs_confirm:{text, enabled_count}} | {ok, enabled}
                                       привязанный менеджер — 403 out_of_scope; выключение без
                                       confirm не пишет; включение сразу пишет reject_rules_enabled
  Делегат (магазин баллов — плитка «🛍 Магазин», вычисляемая: me.sections.shop, пока витрина
  открыта и на ней есть товары; `game_gate` + section coins, как у монет; `shop.py`):
  GET  /app/api/shop               -> {title, balance, balance_text, reserve_on, items[{id,title,
                                       price,price_text,stock_left|null,stock_text|null,
                                       photo_file_id|null,status:ok|sold_out|limit|short,note|null,
                                       can_take,confirm_text|null}], reservations[{id,code,title,
                                       price,code_text,cancel_confirm_text}], texts{}, empty_text?}
                                       404 {"reason":"shop_closed","text"} — витрина скрыта
  POST /app/api/shop/reserve {item_id, request_id, price} -> {reservation{id,code,title,price},
                                       balance, text}; price — цена на подтверждении, сверка в
                                       транзакции списания. Тот же (telegram_id, request_id) —
                                       тот же ответ после повтора и нового процесса; другой
                                       товар — 409 request_conflict
                                       400 bad_request; 404 shop_closed; 409 {"reason":
                                       "reserve_off"|"sale_error"|"request_conflict"|
                                       "price_changed"|"price_required","text"}; price_changed и
                                       price_required ещё несут price, confirm_text, item_id —
                                       списания нет, клиент снова показывает подтверждение
  POST /app/api/shop/reservations/{id}/cancel -> {balance, text}; 409 {"reason":"gone","text"}
                                       (чужая, уже выдана или отменена)
  GET  /app/api/shop/reservations/{id}/qr -> {code, qr: "data:image/png;base64,…"};
                                       404 {"reason":"gone","text"}

Коды ошибок — всегда JSON-тело с полем `reason`:
  401 {"reason": "no_auth"}        — ни initData, ни cookie
  401 {"reason": "bad_initdata"}   — подпись не сошлась / протух auth_date  -> фронт: «Откройте заново»
  403 {"reason": "staff_only"}     — cookie-ветка без единого права (D-05)
  403 {"reason": "csrf"}           — мутация по cookie без заголовка X-Requested-With: fetch
  403 {"reason": "no_cap", "cap": "..."}       — нет нужной capability
  403 {"reason": "section_off", "section": "..."} — раздел выключен чекбоксом (D-06)
  403 {"reason": "delegate_gate", "kind": "pending"|"rejected"|"unregistered"|"cookie"|"staff_only_mode"}
  503 {"reason": "miniapp_off"}    — тумблер miniapp_enabled = off
  413 {"reason": "too_large", "limit": N}

Мутации по cookie-ветке: заголовок `X-Requested-With: fetch` обязателен (CSRF поверх
`SameSite=Lax`); для initData-ветки не требуется.
"""
from __future__ import annotations

from miniapp.routers import (
    workspace,
    admin_tasks,
    applications,
    certificate_markup,
    chat,
    checkin,
    checkin_enroll,
    coins,
    coins_admin,
    contacts,
    faq,
    files,
    form,
    hooks,
    hub,
    letter,
    lift_reject,
    nudge,
    page,
    profile,
    program,
    qr_card_layout,
    questions,
    reject_rules,
    reserve,
    shop,
    review,
    settings,
    sheets_forms,
    stats,
    submissions,
    tasks,
    training_move,
)

ALL_ROUTERS = [
    workspace.router,
    page.router,
    certificate_markup.router,
    chat.router,
    qr_card_layout.router,
    tasks.router,
    training_move.router,
    profile.router,
    coins.router,
    hub.router,
    letter.router,
    lift_reject.router,
    nudge.router,
    submissions.router,
    files.router,
    review.router,
    stats.router,
    admin_tasks.router,
    coins_admin.router,
    settings.router,
    sheets_forms.router,
    form.router,
    applications.router,
    questions.router,
    faq.router,
    reject_rules.router,
    reserve.router,
    checkin.router,
    checkin_enroll.router,
    program.router,
    contacts.router,
    shop.router,
    hooks.router,
]

__all__ = ["ALL_ROUTERS"]
