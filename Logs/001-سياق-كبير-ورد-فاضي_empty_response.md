# مشكلة #001: سياق كبير (`224,845` حرف) + رد فاضي (`empty_response` / `[content_blocked]`)

- **الحالة:** ✅ مُقفَل بالكامل — الخطوات 4–7 اكتملت وثبت `118/118` اختبار `EXIT_CODE=0` (جلسة 2026-12-10)
- **النطاق:** `D:\SMS\.Open-Code-InfinAll.ai` (`infinall_runtime/prompting.py`, `infinall_runtime/plan_store.py`, `infinall_opencode_bridge.py`, `infinall_runtime/chat_engine.py`, `infinall_runtime/classify.py`, `infinall_runtime/telemetry.py`)

---

## 1) وصف الصورتين المرفوعتين من المستخدم (للوكيل الثاني)
1. **الصورة الأولى (`6:35 AM` — شاشة `Context Pack` في OpenCode Desktop):**
   - الجلسة: `Context Pack` على `Claude Fable 5.2 (Infinall) Max`، عداد السياق الظاهر في الواجهة: `46k`.
   - بعد تنفيذ `Used 14 Shell, Grep, useai-compound_useai_read, Skill`، ظهرت رسالة خطأ حمراء:
     `infinall_terminal_error: [content_blocked] No response came back from the model. Try again. [content_policy: empty_response]`
2. **الصورة الثانية (`6:36 AM` — توسيع قائمة `Used 14 ...` في نفس الجلسة):**
   - يظهر بالتسلسل: `Called useai-compound_useai_read` → `Thought 39s` → `Called useai-compound_useai_read` → `Shell git grep -n -I -E "...|[Pp]rivate|..."` → `Thought 1m 46s` → `Called useai-compound_useai_read` → `Thought 1m 47s` → ثم مباشرة نفس الخطأ الأحمر `infinall_terminal_error: [content_blocked] ... [content_policy: empty_response]`.

---

## 2) الأدلة المؤكدة من اللوجات الفعلية (`D:\SMS\.Open-Code-InfinAll.ai`)
- **الطلب الفاشل (`infinall_turn_logs.jsonl` و`infinall_incidents.jsonl`):**
  - `req_id`: `chatcmpl-fa0f4f3448a545d9`
  - التوقيت: بدأ `2026-12-10T02:09:29` وانتهى `02:11:15.971940+02:00` (`latency=106,903ms`, `tool_calls=0`, `declared_tools=15`, `account=s2***@kjh.mailings.live`).
  - النتيجة: `terminal_block`, `error_code="empty_response"`.
- **تجاوز السقف المتكرر (`context_guard_shadow`):**
  - سجّل نفس الطلب `state="BLOCKED"` عند **`total_input_chars = 224,845`** بينما `safe_ceiling_chars = 180,000` لـ `claude-fable-5-2`.
  - كل الـ 6 طلبات المتتالية من `01:59:58` حتى `02:09:29` كانت `BLOCKED` بين **`213,932`** و**`226,304`** حرف.
- **الحقن الزائد من `plan_store_reinject`:**
  - حُقنت خطة `plan_df684ea53ee8` بحجم **`38,576` حرف** تحتوي **`70` قسم فعلياً** (`SEC_1..SEC_71` باستثناء `SEC_36`) بوضع `failsafe_all_incomplete` فوق سياق متضخم أصلاً.
- **موقع القياس (`infinall_opencode_bridge.py:1105`):**
  - تم التحقق أن `_run_context_guard_shadow_safe` يُستدعى في السطر `1105` **بعد** حقن `last_prompt` في السطر `1080`، أي أن القياس يشمل حجم الحقن فعلاً.
- **تكرار `empty_response` تاريخياً:**
  - ظهر أيضاً يوم `2026-12-09` الساعة `03:50:24` و`08:27:02` على `claude-fable-5-2`.
- **صحة الكوبري نفسه:** `http://127.0.0.1:8024/health` سليم (`status=ok`, `boot_pid=28532`, `pool=3/3`).

---

## 3) السبب الجذري (محدّث بعد مراجعة الوكيل الثاني)
1. **حلقة تغذية راجعة ذاتية (`infinall_opencode_bridge.py:1016-1030`):**
   - الحارس في السطر `1079` يمنع الحقن المزدوج في نفس الطلب فقط، لكنه لا ينظف بلوك `<!-- infinall-plan-injection: ... -->` من رسائل المستخدم قبل `detect_structured_plan` في الدورات التالية، مما يعيد ابتلاع التقارير المحقونة كخطة جديدة ويضاعف الأقسام والمراجعات (`rev=69`).
2. **`max_chars` في `resolve_active_bundle` (`plan_store.py:371-380`) ليس سقفاً حقيقياً:**
   - حلقة `for s in selected` تضيف كل الأقسام غير المكتملة (70 قسماً) بدون فحص حجم الحزمة أو عدد الأقسام (`max_chars` يُفحص فقط لـ `next_sec` في السطر `378`).
3. **فرع الكاشف `prompting.py:506` + تكرار `- -` (`plan_store.py:367`):**
   - المستندات الشرحية بدون `PASS/GATE/المرحلة` تعدّي أحياناً عند وجود قوائم مرقمة/checklists، وتُنتج أقسام `SEC_N`؛ كما أن `f"- {c}"` مع سطر يبدأ بـ `- ` ينتج `- -`.
4. **غياب Fail-Closed + إعادة المحاولة بنفس الحمولة (`chat_engine.py:1308-1329`):**
   - البوابة ما زالت Shadow Only، وعند `PreDeltaEmptyResponse` تعيد المحاولة بنفس الحمولة (`225K` حرف) ثم تخرج بوسم `[content_blocked]` المضلّل (`classify.py:74-85`).

---

## 4) الحل الجذري النهائي المعتمد (بالترتيب الأمثل للتنفيذ)
1. **كسر الحلقة الذاتية (`bridge:1025` + `prompting.py`):** تنظيف أي بلوك بين `<!-- infinall-plan-injection:` و`<!-- /infinall-plan-injection -->` قبل `detect_structured_plan` و`upsert_detected_plan`.
2. **سقف حقيقي وأولوية قص في `resolve_active_bundle` (`plan_store.py`):** حد أقصى للحروف (`max_chars`) + حد أقصى لعدد الأقسام المحقونة (مثلاً `6`) بأولوية: الفهرس ← القيود (بدون `- -`) ← المرحلة النشطة ← البوابات ← الباقي، مع وقف إعادة الحقن وتنبيه إذا وصلت خطة لحد المراجعات المفرط.
3. **تشديد الكاشف (`prompting.py:506`)** لمنع المستندات الشرحية من التحول إلى `SEC_N` بدون إخلال باختبارات الخطط الحالية.
4. **تفعيل Fail-Closed (`HTTP 200` + `finish_reason: "stop"` + `data: [DONE]`، مع `0` طلبات upstream):** تقليص الأقدم عند تجاوز `safe_ceiling_chars` ثم التحقق النهائي وإرجاع توقف آمن (أو إعادة محاولة مخففة عند `empty_response`).
5. **فصل `empty_response` عن `[content_blocked]` (`classify.py:74-85`)** لتحسين دقة التشخيص.
6. **تشغيل كامل `tests.test_infinall_suite` والتأكد من `EXIT_CODE=0`.**

---

## 5) الاختبارات المطلوبة لإقفال المشكلة عند التنفيذ
- اختبار **الحلقة الذاتية:** نص يحتوي بلوك `infinall-plan-injection` كامل → `detect_structured_plan` يرجع `is_plan=False` ولا يرفع `revision`.
- اختبار **ثبات الحجم عبر 10 دورات:** 10 طلبات متتالية بدون نمو `injected_chars` أو عدد الأقسام.
- اختبار **`resolve_active_bundle` تحت الضغط:** 80 قسماً × 2000 حرف مع `max_chars=30000` و`max_sections=6` → الناتج `<= 30000` ويحافظ على الفهرس والقيود والمرحلة النشطة والبوابات، وبدون `- -`.
- اختبار **شكل رد البوابة (Fail-Closed):** فوق السقف → `HTTP 200` + `finish_reason: "stop"` + `0` استدعاءات upstream.
- اختبار **عدم كسر المسار السليم:** طلب `50K` حرف يمر طبيعياً، + فصل وسم `empty_response` عن `[content_blocked]`.
- تشغيل كامل `tests.test_infinall_suite` (`110+` اختبار) والتأكد من `EXIT_CODE=0`.

---

## 6) التصحيحات الدقيقة المُنجزة (جلسة 2026-12-10)

### التصحيح الأول — مسار `explicit_pg == 0` في `prompting.py:510` (تم إصلاحه في الخطوة 3)
- الكاشف `detect_structured_plan` في `prompting.py` السطر `~510` كان يجتاز مسار `explicit_pg == 0` ويحوّل أي مستند شرحي طويل (فيه قوائم مرقمة) إلى أقسام `SEC_N` حتى بدون كلمات `PASS/GATE/المرحلة`.
- النتيجة: مستند الـ `71` قسماً المخزّن (حُقن منه `70` قسماً في `plan_df684ea53ee8`) تضخم من مستندات شرحية، وتم تشديده الآن لاشتراط `checklist_matches >= 3`.

### التصحيح الثاني — الفرق بين 70 قسماً محقوناً و71 مخزناً (تم إصلاحه بالخطوتين 1 و2)
- السجل اللحظي (`context_guard_shadow`) أفاد بـ `71` قسماً نشطاً، لكن `resolve_active_bundle` حقن فعلياً **`70` قسماً** (`SEC_1..SEC_71` ما عدا `SEC_36`) لأن `SEC_36` لم يمر شرط `not completed`.
- هذا الفرق كان مخفياً لأن العداد المُسجَّل هو إجمالي الأقسام في `plan_store` لا عدد المحقون فعلاً.

### التصحيح الثالث — Fail-Closed + فصل `empty_response`
- **`infinall_opencode_bridge.py`:** بوابة `_run_context_guard_fail_closed` تقيس الحجم بعد الضغط وقبل أي upstream. لو `BLOCKED`: ترجع `HTTP 200` + `finish_reason: "stop"` + `data: [DONE]` مع `0` استدعاءات upstream. طلبات الـ compaction الداخلية مستثناة.
- **`infinall_bridge_config.json`:** أضيف مفتاح `"fail_closed": true` تحت `context_guard` بجانب `shadow_mode`.
- **`infinall_runtime/classify.py`:** `empty_response` بقى تصنيف مستقل (`classification: "empty_response"`) من غير `[content_blocked]` في الرسالة، مع الإبقاء على `[content_policy: empty_response]` لمنع إعادة المحاولة في OpenCode. أخطاء الحجب الحقيقية فاضلة `content_blocked` من غير تغيير.
- **`infinall_runtime/telemetry.py`:** `context_guard_blocked` و`context_guard_enforce_error` أضيفا لـ `_NON_FAILURE_INCIDENT_KINDS` فلا يرفعوا `requests_failed` ولا `last_error`.
- **`infinall_runtime/config.py`:** `fail_closed` أضيف لقائمة المفاتيح المدعومة.

---

## 7) الدروس المستفادة
- **لا ترسل نفس الحمولة عند فشل `empty_response`:** لو السبب حجم السياق (`225K > 180K`)، إعادة المحاولة بنفس الحمولة على حساب تاني مضيعة للرصيد والوقت.
- **المسميات الدقيقة للأخطاء أساس التشخيص:** خلط `empty_response` مع `[content_blocked]` يضلّل المستخدم والوكلاء.
- **مستندات الشرح الطويلة (`71` قسم `SEC_`) ليست خطط تنفيذ:** يجب عزلها عن `plan_store_reinject`.
- **الفرق بين المخزون والمحقون:** عداد الأقسام في `plan_store` يختلف عن عدد الأقسام المحقونة فعلاً — السجل اللحظي وحده لا يكفي للتشخيص.
- **Shadow Mode ≠ Fail-Closed:** القياس وحده بدون بوابة منع لا يحمي من تجاوز السقف. `fail_closed: true` مطلوب بجانب `shadow_mode: true`.
