# 📁 سجل المشاكل والحلول الجذرية (`Logs`)

> **الغرض:** توثيق كل مشكلة تشغيلية في ملف مستقل يجمع **المشكلة + الأدلة من اللوجات + السبب الجذري + الحل النهائي + الاختبارات + الدروس المستفادة** لمنع تكرارها نهائياً.

---

## فهرس المشاكل المسجلة

- **`#001` — تضخم السياق (`224,845` حرف) + الرد الفاضي (`empty_response` / `[content_blocked]`)**
  - **الحالة:** ✅ مُقفَل بالكامل — الخطوات `1–7` اكتملت، `118/118` اختبار `EXIT_CODE=0` (2026-12-10)
  - **الملخص:** تم إغلاق المشكلة جذرياً عبر: (1) كسر حلقة `plan_store_reinject` في `prompting.py` والكوبري، (2) فرض سقف `max_chars` و`max_sections=6` في `plan_store.py` (`70` قسم محقون من أصل `71` مخزناً)، (3) تشديد الكاشف عند `prompting.py:510` (مسار `explicit_pg == 0`), (4) بوابة Fail-Closed (`HTTP 200` + `stop` + `[DONE]` + `0` upstream) عبر `fail_closed: true` و`_run_context_guard_fail_closed`، (5) فصل `empty_response` عن `[content_blocked]` في `classify.py` وتحصين العدادات في `telemetry.py`.
  - **الملف الكامل:** [001-سياق-كبير-ورد-فاضي_empty_response.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/001-سياق-كبير-ورد-فاضي_empty_response.md)

- **`#002` — تكرار قراءة الملفات (`Read`/`Grep`) وثقل الجلسة**
  - **الحالة:** ✅ مُقفَل بالكامل — `128/128` اختبار (`Ran 128 tests in 24.490s`)، `EXIT_CODE=0` (2026-12-10)
  - **الملخص:** تم إغلاق المشكلة جذرياً مع `#004` عبر: (1) فهرس الملفات والاستعلامات المفحوصة (`Already inspected files/queries (do NOT re-read unchanged):`) والاحتفاظ بآخر `30` حدث أداة داخل `<COMPACTED_CONTEXT_LEDGER>` وتحديثه عند تقليص الميزانية في `prepare_infinall_turns_with_meta` مع فحص حتى 60 سطر وإشارة `end of file` في `_extract_structural_hints`، (2) إضافة كاشف حلقة القراءة `detect_read_loop()` في `prompting.py` وتصديره في `infinall_runtime/__init__.py`، (3) حقن تلميح `<READ_LOOP_GUARD>` قبل الإرسال في `infinall_opencode_bridge.py` وتسجيل حدث `read_loop_nudge` غير المسبب للأعطال في `telemetry.py` بإعدادات `read_loop_max_consecutive_turns=8` و`read_loop_duplicate_threshold=2`، (4) إضافة 3 اختبارات `ReadLoopAndLedgerIndexTests` واجتياز السويت الكامل `128/128` (`EXIT_CODE=0`).
  - **الملف الكامل:** [002-تكرار-قراءة-الملفات-وثقل-الجلسة.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/002-تكرار-قراءة-الملفات-وثقل-الجلسة.md)

- **`#003` — كسر استدعاء الأداة (`BRIDGE_TOOL_PARSE_ERROR`) + تأخير البول (`429` / `revoked`)**
  - **الحالة:** ✅ مُقفَل بالكامل — نُفذت الأولوية 1 و2، `125/125` اختبار `EXIT_CODE=0` (2026-12-10)
  - **الملخص:** إضافة عامل التحضير الخلفي (`pool_prewarm` بحد `ready_target=10` و`target_pool_size=10`), الحفاظ على التوكن الصالح عند `504` وتصنيف `auth_lost_after_transient`, التبريد المتدرج حتى `120s`, تتبع الانشغال `(busy, needs_refresh, lru)`, إضافة `repair_tool_json_locally()` لإصلاح أقواس الإغلاق الزائدة محلياً قبل السيرفر، وحماية `_run_repair_sync` عند `429`.
  - **الملف الكامل:** [003-كسر-استدعاء-الاداة-JSON-وتاخير-429-البول.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/003-كسر-استدعاء-الاداة-JSON-وتاخير-429-البول.md)

- **`#004` — بطء القراءة المقطّعة في OpenCode مقارنةً بالموقع والمحررات المباشرة**
  - **الحالة:** ✅ مُقفَل بالكامل — `128/128` اختبار (`Ran 128 tests in 24.490s`)، `EXIT_CODE=0` (2026-12-10)
  - **الملخص:** تم إغلاق المشكلة جذرياً مع `#002` عبر: (1) تثبيت توجيه `AVOID SMALL-SLICE LOOPS` في برومبت النظام (`prompting.py`) لقراءة الكتلة الكاملة المطلوبة في طلب واحد مجمّع ومنع إعادة قراءة المسارات الموجودة بالسياق أو `<COMPACTED_CONTEXT_LEDGER>`، (2) فهرس الملفات المفحوصة + كاشف `detect_read_loop()` وحقن `<READ_LOOP_GUARD>` في `infinall_opencode_bridge.py` عند تكرار القراءة المقطّعة أو المتتالية، (3) رفع البول إلى `10/10` حسابات جاهزة (تم حله في `#003`) وتشغيل الكوبري المحدّث بالكامل.
  - **الملف الكامل:** [004-بطء-القراءة-المقطعة-في-OpenCode-مقابل-الموقع.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/004-بطء-القراءة-المقطعة-في-OpenCode-مقابل-الموقع.md)

- **`#005` — اختفاء عرض الوقت (`AM/PM`) وظهور `tok/s` بعد تحديث `OpenCode 2.5.1`**
  - **الحالة:** ✅ مُقفَل بالكامل — تم تطبيق باتش `app.asar` (`PATCH_EXIT=0`) + إصلاح `is_asar_up_to_date()` (`ASAR_UP_TO_DATE=True`) وإعادة تشغيل `OpenCode.exe` (2026-12-10)
  - **الملخص:** تحديث OpenCode `2.5.1` أضاف `,media:!0` في `route-D4j7qKjs.js` فأوقف `apply_route_patch` عند `m_top` وحارس الأمان ألغى تركيب الباتش؛ تم تحديث `patch_opencode_ui.py` لدعم `2.4.x` و`2.5.1` وإضافة مرونة `footer_show_tokens_per_sec` و`locale` في `opencode_ui_config.json`.
  - **الملف الكامل:** [005-اختفاء-عرض-الوقت-بعد-تحديث-OpenCode.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/005-اختفاء-عرض-الوقت-بعد-تحديث-OpenCode.md) | **دليل الشكل:** [توثيق-شكل-الساعة-والفوتر-OpenCode.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/توثيق-شكل-الساعة-والفوتر-OpenCode.md)


---

## ⚠️ تنبيهات وأخطاء شائعة في أوامر التحقق (لعدم تكرارها)
- **خطأ أمر `py_compile` على ملفات `.md`/`.json` + أخطاء كتابة المسارات العربية:**
  - رُصدت حالة قام فيها الوكيل بتشغيل `py_compile` على ملف `.md` مع خطأ مطبعي في كتابة المسار العربي أثناء التحقق.
  - **القاعدة الإلزامية:** `python -m py_compile` يُستخدم **فقط** لملفات `.py`؛ وللتحقق من `.json` يُستخدم `json.load`؛ وللتحقق من ملفات `.md` (خصوصاً المسارات العربية) تُستخدم أداة `Read` أو `Test-Path` مباشرة بدلاً من محاكاة فحص أو كتابة المسار من الذاكرة.
