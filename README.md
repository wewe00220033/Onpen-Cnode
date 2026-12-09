# Onpen-Cnode (`Infinall OpenCode Bridge` + `infinall-guard`)

مستودع متكامل يوفّر **جسر Pure-HTTP متوافق مع OpenAI API** على المنفذ الافتراضي `127.0.0.1:8024` لتشغيل موديلات الذكاء الاصطناعي ومجالس التحكيم المتعددة (`Model Council`) داخل **OpenCode**، مع بث تفكير حي (`Thought` / `reasoning_content` من أول لحظة)، وتعافٍ ذاتي من عواصف `429`، ونظام تشخيص تلقائي (`/v1/diagnostics` + `--diagnostics`)، وإضافة حماية وتعافٍ تلقائي (`infinall-guard`)، وحزمة اختبارات شاملة (**`79 Python + 18 Node`**).

> 🤖 **للتشغيل والتفعيل التلقائي عبر أي ذكاء اصطناعي:** افتح ملف [`AI_SETUP_PROMPT.md`](AI_SETUP_PROMPT.md)، انسخ البرومبت الجاهز فيه وأرسله مباشرةً لأي وكيل AI ليقوم بتثبيت الاعتماديات وضبط OpenCode وتشغيل الجسر والاختبارات تلقائياً.

---

## ✨ أبرز المميزات المعمارية

- **محرك Pure-HTTP خالص (`infinall_runtime/`):**
  - إدارة تجمع الحسابات وتدوير `refresh_token` أحادي الاستخدام تحت قفل ملفات `FileLock` ومنع الحرق (`Burn Guard`) مع جولة استرداد ثانية للحسابات الجاهزة في [`infinall_runtime/accounts.py`](infinall_runtime/accounts.py).
  - محرك بث SSE متين في [`infinall_runtime/chat_engine.py`](infinall_runtime/chat_engine.py) يدعم استكمال `?after=` عبر انقطاعات الـ CDN، وتجاوز دفعات `429` بدون هيدرز على `/events` و`/chat` و`/auth/refresh` داخلياً (`max_inline_pool_wait_sec: 24s`)، وتجديد `401` الموحد لنفس الحساب، وإنقاذ `502/504`/Timeout عبر `GET /api/v1/chat/api/runs`، ورصد `run_end(status="interrupted")`.
  - بث التفكير الحي (`Thought` / `delta.reasoning_content`) من الثانية `0.01` عبر `ThinkingStreamParser` في [`infinall_runtime/toolcall.py`](infinall_runtime/toolcall.py) و[`bind_stream_status_hook`](infinall_runtime/chat_engine.py) (مع فصل ذكي لـ `<think>...</think>` بعيداً عن كتل الكود)، بالإضافة لمحاكاة وصيانة `tool_calls` ومنع لف الأسئلة والكلام العادي داخل مربعات الكود (`PLAIN PROSE OUTSIDE CODE BOXES`).
  - نظام تشخيص تلقائي حي عبر `/health` و`/v1/diagnostics` وأمر `python infinall_chat.py --diagnostics` في [`infinall_runtime/telemetry.py`](infinall_runtime/telemetry.py)، وحذف البريد المؤقت تلقائياً بعد الإنشاء + `--purge-tempmail` في [`infinall_create.py`](infinall_create.py).
  - ضغط السياق الذكي وحماية الهدف النشط (`<ACTIVE_USER_GOAL_PINNED>`) و`<middle_ledger>` في [`infinall_runtime/prompting.py`](infinall_runtime/prompting.py) و[`infinall_runtime/sessions.py`](infinall_runtime/sessions.py).
- **المجالس متعددة الموديلات ([`infinall_runtime/council.py`](infinall_runtime/council.py)):**
  - `council`: مجلس الموقع الرسمي المحدّث إلى ثلاثي كلاود فقط (`claude-opus-5-5` + `claude-sonnet-5-5` + `claude-fable-5-2` برئاسة `claude-opus-5-5`) مع ضغط تاريخ `final-only`.
  - `council-deep`: مجلس التحكيم المحلي (`Claude Opus 5.5` + `GPT-6.2 Astra` + `Claude Fable 5.2` بحكم `Claude Fable 5.2`) مع علامات بنيوية محمية ضد التزوير.
- **إضافة OpenCode (`plugin/` + `shared/terminal_markers.json`):**
  - إضافة `infinall-guard` المعزولة لمزود `infinall` لكشف الأخطاء القاتلة، ومنع حلقات التكرار اللانهائية، وفتح بطاقة استعادة تفاعلية (`revert_edit` / `compact_new_chat` / `end_session`).

---

## 📂 هيكل المستودع

- `infinall_opencode_bridge.py` — خادم FastAPI المتوافق مع `/v1/chat/completions`, `/v1/models`, `/health`, `/v1/diagnostics`, `/v1/progress`, و`/v1/admin/sync-models`.
- `infinall_runtime/` — الوحدات الأساسية (`config.py`, `contracts.py`, `accounts.py`, `chat_engine.py`, `council.py`, `prompting.py`, `sessions.py`, `shield.py`, `telemetry.py`, `toolcall.py`, `transport.py`, `classify.py`, `context_guard.py`).
- `plugin/` — إضافة الحراسة `infinall-guard` (`index.js`, `guard_core.mjs`, `plugin_config.json`).
- `shared/terminal_markers.json` — المصدر الوحيد المعتمد لعلامات وأكواد التوقف المشتركة بين الخادم والإضافة.
- `tests/` — اختبارات الوحدة والتكامل (`tests/test_infinall_suite.py` + `tests/plugin.test.mjs`).
- `infinall_chat.py` / `infinall_refresh.py` / `infinall_create.py` — أدوات CLI مستقلة للدردشة وتجديد التوكنات والتسجيل التلقائي.
- `tempmail/` — حزمة البريد المؤقت المدمجة (`Pure HTTP`: `tempmail.py`, `core/`, `providers/`) لتمكين `infinall_create.py` مباشرة على أي جهاز.
- `infinall_bridge_config.json` — ملف الإعدادات المركزي (يُحظر وضع أسرار حية داخله).
- `accounts_infinall.example.json` — قالب إنشاء ملف `accounts_infinall.json` محلياً.
- `AI_SETUP_PROMPT.md` — برومبت التشغيل والتفعيل الآلي للذكاء الاصطناعي.
- `FABLE_COLLAB_LOG.md` / `دوسيه-مزود-infinall.md` / `notes.txt` — سجلات التطوير والتحليل المعقّمة من أي بيانات حساسة أو شخصية.

---

## 🚀 التشغيل السريع يدوياً

1. **تثبيت الاعتماديات (`Python 3.10+` و`Node 20+`):**
   ```bash
   pip install -r requirements.txt
   ```
2. **إعداد ملف الحسابات محلياً (مطلوب قبل التشغيل الحي):**
   - انسخ `accounts_infinall.example.json` إلى `accounts_infinall.json` وأضف بيانات حسابك الصالحة (محمي بـ `.gitignore` ولن يُرفع لـ Git).
3. **تشغيل كل الاختبارات:**
   - على Windows:
     ```cmd
     run_tests.cmd
     ```
   - على Linux / macOS:
     ```bash
     python -m unittest -v tests/test_infinall_suite.py
     node --test tests/plugin.test.mjs
     ```
4. **تشغيل الجسر:**
   - على Windows: شغّل `start_infinall_bridge.bat` (أو `stop_infinall_bridge.bat` للإيقاف).
   - عبر Python مباشرة:
     ```bash
     python -X utf8 infinall_opencode_bridge.py --replace
     ```
5. **التحقق من الجاهزية:**
   - افتح أو استعلم `http://127.0.0.1:8024/health`، واربط `plugin/` داخل `~/.config/opencode/plugins/infinall-guard`، ثم شغّل مزامنة الموديلات أو أضف مزود `infinall` في `~/.config/opencode/opencode.json`.

---

## 🔒 سياسة الأمان والخصوصية

- هذا المستودع العام **خالي تماماً** من أي حسابات حية، أو توكنات JWT/PAT، أو ملفات `HAR`، أو سجلات تشغيل شخصية، مع تعتيم جميع الإيميلات ومسارات النظام الخاصة في الوثائق التاريخية.
- القيمة الافتراضية `infinall-local-pool` في `infinall_bridge_config.json` مخصصة للاستخدام المحلي فقط على `127.0.0.1:8024` — غيّرها فوراً إذا عرضت الخدمة على أي واجهة شبكية خارجية.

## 📄 الترخيص

مرخص بموجب رخصة [MIT](LICENSE).
