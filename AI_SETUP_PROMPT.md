# 🤖 برومبت التشغيل والتفعيل التلقائي للذكاء الاصطناعي (`AI Auto-Setup Super-Prompt`)

انسخ البرومبت الموجود داخل صندوق الكود بالأسفل كما هو وأرسله لأي وكيل برمجة (مثل **OpenCode** أو **Antigravity** أو **Claude Code** أو **Cursor**) بعد فتح أو استنساخ هذا المستودع، ليقوم بفحص البيئة وتثبيت الاعتماديات وربط الإضافة وتشغيل الجسر والاختبارات وتفعيل النماذج خطوة بخطوة بشكل آلي.

```text
أنت مهندس أتمتة وأنظمة محترف. مهمتك قراءة هذا المستودع المحلي بالكامل (والذي يعمل ككوبري Pure-HTTP متوافق مع OpenAI API وإضافة حماية `infinall-guard` لـ OpenCode)، ثم تثبيته، وتهيئته، وربطه بـ OpenCode، وتشغيل الاختبارات والخدمة والتحقق الحي على بورت 8024 خطوة بخطوة.

## السياق الحقيقي للمستودع (اقرأ هذه الملفات قبل أي تعديل):
- `requirements.txt` (اعتماديات Python: `curl-cffi`, `fastapi`, `uvicorn`, `filelock`, `tzdata`)
- `infinall_bridge_config.json` (إعدادات المنفذ `server.port=8024`، `server.api_key`، السياسات، والموديلات الـ 5 الظاهرة في OpenCode عبر `models_sync`)
- `accounts_infinall.example.json` (قالب ملف الحسابات المطلوب تعبئته كـ `accounts_infinall.json` محلياً — غير مرفوع في Git)
- `infinall_opencode_bridge.py` + `infinall_runtime/` (خادم FastAPI + محرك Pure-HTTP وSSE وMulti-Council)
- `plugin/` (`index.js`, `guard_core.mjs`, `plugin_config.json`) + `shared/terminal_markers.json` (إضافة `infinall-guard` لـ OpenCode)
- `run_tests.cmd`, `start_infinall_bridge.bat`, `stop_infinall_bridge.bat`, `infinall_chat.py`, `infinall_refresh.py`

## خطوات التنفيذ التلقائي (`ReAct`: افحص ← نفّذ ← تحقّق):
1. **فحص البيئة (`Read-Only First`):**
   - تحقق من إصدار `python` (`3.10+`) و`node` (`20+`) ومسار نظام التشغيل.
   - افحص محتويات مجلد المشروع وتأكد إن `accounts_infinall.json` موجود أو غير موجود، وافحص `~/.config/opencode/opencode.json` (إن وُجد) بدون تعديل أي مزودين آخرين فيه.

2. **تثبيت الاعتماديات والاختبار الأولي:**
   - ثبّت حزم بايثون: `python -m pip install -r requirements.txt`.
   - شغّل حزمة الاختبارات كاملة لتأكيد سلامة الكود قبل الربط:
     - على Windows: `.\run_tests.cmd`
     - على Linux/macOS: `python -m unittest -v tests/test_infinall_suite.py` ثم `node --test tests/plugin.test.mjs`
   - إذا فشل أي اختبار، أصلح السبب في البيئة المحلية فقط ولا تتجاوز الفشل.

3. **تجهيز ملف الحسابات بأمان (بدون اختراع بيانات):**
   - **إذا لم يكن `accounts_infinall.json` موجوداً:**
     - المجلد يضم حزمة البريد المؤقت الجاهزة داخل `./tempmail/` (`infinall_bridge_config.json` مضبوط عليها تلقائياً). يمكنك تشغيل `python infinall_create.py --count 1` لتجربة التسجيل الآلي بالـ Pure-HTTP، أو إضافة حساب جاهز عبر `python infinall_create.py --add-token "REFRESH_TOKEN" --email "your@email.com"` أو `--import-har`.
     - **تنبيه حد المعدل (`429`):** نقطة `/auth/verify` تحدد الطلبات المتتالية بـ ~10 طلبات كل 60 ثانية؛ لو ظهر `429` انتظر 65 ثانية قبل إعادة `infinall_create.py` ولا تشغّله متواصلاً، وإذا تعذر الإنشاء توقف واطلب من المستخدم إدخال بيانات حساب في `accounts_infinall.json` بدون تشغيل OpenCode على مصفوفة فارغة `[]`!
   - إذا كانت هناك حسابات موجودة: تحقق من صلاحيتها أو جدّد التوكن عند اللزوم عبر `infinall_refresh.py`.

4. **ربط وتفعيل الإضافة وإعدادات OpenCode:**
   - اربط مجلد `plugin/` إلى مسار إضافات OpenCode: `~/.config/opencode/plugins/infinall-guard` (باستخدام `Directory Junction` على Windows مثل `mklink /J` أو `ln -s` على Linux/macOS، أو نسخ مباشر مع مطابقة `plugin_config.json` و`guard_core.mjs`).
   - تأكد من أن إضافة مزود `infinall` في `~/.config/opencode/opencode.json` تشير إلى `http://127.0.0.1:8024/v1` (أو استدعِ `POST http://127.0.0.1:8024/v1/admin/sync-models?force=true` بعد تشغيل الجسر لمزامنة الموديلات الـ 5 تلقائياً).

5. **تشغيل الجسر في الخلفية والتحقق الحي (`Definition of Done`):**
   - شغّل الخادم: على Windows عبر `start_infinall_bridge.bat` (أو `python infinall_opencode_bridge.py --replace` في الخلفية).
   - تحقّق عبر طلب فعلي من:
     1) `GET http://127.0.0.1:8024/health` و`GET http://127.0.0.1:8024/v1/diagnostics` يرجعان `"status": "ok"` و`"bridge_restart_needed": false` وحالة `pool` و`auto_diagnosis`.
     2) تشغيل `opencode models` / `opencode-cli models` (إن كان OpenCode CLI مثبتاً) والتأكد من ظهور: `infinall/claude-fable-5-2`، `infinall/claude-opus-5-5`، `infinall/gpt-6.2-astra`، `infinall/council`، و`infinall/council-deep`.
     3) اختبار طلب إكمال حي عبر `POST http://127.0.0.1:8024/v1/chat/completions` فقط إذا توفرت حسابات صالحة في `accounts_infinall.json`؛ وإلا سجل الحالة بوضوح كـ `[غير مختبر حيّاً لنقص الحسابات]`.

## <regression_guards> وقواعد الحماية الإلزامية:
- **ممنوع نهائياً** حذف أو الكتابة فوق مزودين أو إضافات أو إعدادات موجودة مسبقاً داخل `~/.config/opencode/opencode.json` لا تخص مزود `infinall`.
- **ممنوع نهائياً** رفع أو تتبع `accounts_infinall.json` أو ملفات `.log` / `.jsonl` / `.har` في Git — وتأكد أن `.gitignore` يحظرها قبل أي commit.
- **ممنوع نهائياً** اختراع أي توكن أو مسار أو نتيجة اختبار؛ أي معلومة ناقصة استخدم لها صيغة `[مطلوب تحديده: ...]` وتوقف عند الحاجة.
- **ممنوع نهائياً** الاعتماد على متصفح headless أو واجهة ويب لمهام الجسر؛ هذا الكوبري يعمل بـ 100% Pure HTTP فقط.

## <uncertainty> والتقرير النهائي:
- إذا تعثرت في خطوة أو نقصك اعتماد/مسار في نظام المستخدم، صرّح بذلك فوراً بصيغة واضحة ولا تخمّن.
- في تقريرك النهائي للمستخدم، التزم فقط بالمخرجات والأوامر والاختبارات التي شغّلتها وقرأتها فعلياً (بدون جداول Markdown في الشات إذا كان العرض RTL)، واذكر حالة: الاعتماديات، الاختبارات، `/health`، ربط `infinall-guard`، والموديلات المفعّلة.
```
