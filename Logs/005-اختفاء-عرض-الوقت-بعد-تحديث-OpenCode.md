# مشكلة #005: اختفاء عرض الوقت (AM/PM) وظهور `tok/s` بعد تحديث `OpenCode 2.5.1`

- **الحالة:** ✅ مُقفَل بالكامل — تم تطبيق الباتش على `app.asar` (`OpenCode 2.5.1`) + إصلاح `is_asar_up_to_date()` (`ASAR_UP_TO_DATE=True`) وإعادة تشغيل OpenCode (2026-12-10)
- **النطاق:** `D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py` (المصدر الرئيسي لباتش الواجهة)، و[opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json)
- **دليل التخصيص وتغيير الشكل:** [توثيق-شكل-الساعة-والفوتر-OpenCode.md](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/توثيق-شكل-الساعة-والفوتر-OpenCode.md)

---

## 1) الأعراض والمشكلة
- في شريط الفوتر أسفل ردود المساعد في OpenCode Desktop (`2.5.1`)، اختفى توقيت الساعة (`AM/PM` / `ص/م` بتوقيت القاهرة) وعاد يظهر الشكل الخام للبرنامج:
  `💎 Claude Opus 5.5 (Infinall) Max · 1m 26s · 1.5 tok/s`

---

## 2) السبب الجذري بالأدلة (من `opencode_ui_guard.log` و`app.asar`)
1. نزل تحديث **`OpenCode Desktop 2.5.1`** (بدلاً من `2.4.6`), وتغيّر كود ملف `out/renderer/assets/route-D4j7qKjs.js`:
   - أُضيفت الخاصية `,media:!0` في استدعاء مكون النص `Gd(...)` بسطر العرض الرئيسي للمساعد.
   - نُقل شريط الـ `Meta` السفلي إلى دالة فرعية `function h()`.
2. في `D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py`، فشل تعبير `m_top` في مطابقة `,media:!0` (`RuntimeError: Assistant top slot anchor count=0`), فتم تخطي باتش `route_footer`.
3. حارس الأمان في `patch_opencode_ui.py:1542` أوقف تحديث `app.asar` بأمان برسالة:
   `Patch marker missing in out/renderer/assets/route-D4j7qKjs.js after ASAR pack!` (موثقة في `D:\SMS\.hRhR_gateway-service\opencode_ui_guard.log`).

---

## 3) الحل المنفّذ والاختبار
1. أُخذت نسخة احتياطية: `D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py.bak_20261210_251`.
2. **تحديث `apply_route_patch()`** لدعم `,media:!0` الاختيارية (`(?:,media:!0)?`) بحيث يعمل بسلاسة على `OpenCode 2.4.x` و`OpenCode 2.5.1` معاً.
3. **إضافة مرونة شكل الفوتر بدون إعادة باتش (`opencode_ui_config.json` ← `footer`):**
   - إضافة مفتاح `"footer_show_tokens_per_sec": false` (افتراضياً `false` لعرض الوقت بدلاً من `tok/s` كما كان سابقاً، مع إمكانية تفعيله `true` في أي وقت لعرضهما معاً: `الوقت · 1.5 tok/s`).
4. **اختبار الذاكرة + Node syntax check على `OpenCode 2.5.1` الفعلي:**
   - `SYNTAX_CHECK=OK LEN=784984 MISSING_MARKERS=[]` (كل علامات `REQUIRED_ROUTE_MARKERS` سليمة 100%).
5. **التطبيق الفعلي وإصلاح `is_asar_up_to_date()` (2026-12-10):**
   - تم إغلاق `OpenCode.exe` وتشغيل `patch_opencode_ui.py` بنجاح (`PATCH_EXIT=0`، `[SUBPATCHES] applied=['route_footer', 'main_renderer_icons', 'dropzone_variant_lock', 'main_ipc_config', 'preload_ui_config', 'index_html_enhancer']`).
   - رُصدت علة جانبية أثناء الفحص: `OpenCode 2.5.1` يحتوي 3 ملفات `route-*.js` (`route-BIR972LC.js`، `route-D4j7qKjs.js`، `route-rMaJo6kE.js`)، فكانت `is_asar_up_to_date()` تفحص أول ملف أبجدياً (`route-BIR972LC.js`) وترجع `False` رغم نجاح الباتش في `route-D4j7qKjs.js`! تم تعديل `is_asar_up_to_date()` لفحص كل ملفات `route-*.js` والنجاح إذا تطابق الملف الفعلي (`PY_COMPILE=0`، `ASAR_UP_TO_DATE=True`) وإعادة تشغيل `OpenCode.exe`.
