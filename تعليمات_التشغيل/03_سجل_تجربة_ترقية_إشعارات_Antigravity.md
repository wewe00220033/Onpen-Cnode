# 🧪 03 — سجل التجربة الحية: ترقية إشعارات `Antigravity IDE` إلى معمارية ديناميكية بالتعاون مع `Claude Fable 5.2 Max`

- **تاريخ التنفيذ:** `2026-12-08` (توقيت القاهرة `UTC+02:00`)
- **جلسة OpenCode المرئية (بدون `--archived`):** `ses_dabd22016ffe7WioBt8Pp48rsl` (`Antigravity x Fable 5.2: Lifelong Dynamic Notifications Co-Design`)
- **الموديل المشارك:** `infinall/claude-fable-5-2#max` (`🔥 Claude Fable 5.2 (Infinall) Max`) عبر الكوبري `:8024`
- **المشروع المستهدف (Single Source of Truth):** [`D:\SMS\Antigravity-IDE-Notification`](file:///D:/SMS/Antigravity-IDE-Notification)

---

## 1. سبب الحاجة للتعاون والمشكلة الأصلية

- بعد تحديث `Antigravity IDE` إلى `2.10.0`، ظهر مؤشر `⚠ Notif: Safe Mode` لأن مرساة `RE_OUTER_NOTIFY` القديمة كانت تمتد من `showBrowserNotification` إلى `showNotification` المجاورة، فانهارت بمجرد إضافة دوال جديدة بينهما (`dismissBrowserNotification` و`clearBrowserNotifications`).
- أراد المالك ترقية المنظومة بالكامل لتصبح **ديناميكية صامدة ضد التحديثات المستقبلية** (لا تعتمد على رقم إصدار أو ترتيب دوال أو أسماء متغيرات مصغّرة)، وبالتعاون المعماري والمراجعة المباشرة مع **`Claude Fable 5.2 Max`**.

---

## 2. مسار الجولات بين `Antigravity` و`Claude Fable 5.2 Max`

### الجولة 1 — `Co-Design` قبل التعديل (`--agent plan`, `210.31s`, `8` أدوات)
- فحص فابل الملفات الخمسة المعيارية في [`D:\SMS\Antigravity-IDE-Notification\notifications\`](file:///D:/SMS/Antigravity-IDE-Notification/notifications) (بدون تحميل ملف الـ IDE الضخم `5.4MB` في السياق).
- رصد **15 `Edge Case`** وأصدر خطة من **31 خطوة**:
  1. نقل تعديلات Windows Toast بالكامل إلى وقت التشغيل via اعتراض `child_process` (`execFile`, `execFileSync`, `spawn`, `spawnSync`) مع الحفاظ على `util.promisify.custom` وعدم تعديل كائنات المتصل (`options`/`env`)، ووضع Sentinel `AGY_NOTIFY_FORMATTED=1`.
  2. بناء ماسح بنيوي صفري الاعتماديات (`structural_scanner.js`) لاستخراج نطاقات الدوال بتوازن الأقواس والأوتار والتعليقات والتعابير النمطية والـ `template literals` المتداخلة.
  3. فصل كل قدرة (`Capability`) مستقلة في الباتش (`Partial Mode`: `Notif: Partial` vs `Notif: On` vs `Notif: Safe Mode`) مع fallback لتغليف `webview.html` وامتداد CSP `frame-src`.
  4. تسجيل الحالة الصحية الحية (`getHealth()` + counters) في البروكسي ومؤشر شريط الحالة مع زر نسخ تقرير التشخيص.

### الجولة 2 — التفتيش الأول بعد التنفيذ (`--session ses_dabd22016ffe7WioBt8Pp48rsl --agent build`, `135.19s`, `22` أداة)
- شغّل فابل بنفسه `node --test` (`11/11`) و`unittest` (`3/3`) وأصدر **`VERDICT: PASS_WITH_MAJORS`** مع رصد **Major 1** واضح:
  - [`main_js_rewriter.js`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/core/main_js_rewriter.js) في طبقة واجهة الويب L1 ما زال معتمداً على Regexes أكثر من كونه Structural Scanner.
  - ومعه 3 ملاحظات دقيقة: دعم `class-field arrow functions` في الماسح، دعم CSP `default-src` بدون `frame-src` في fallback الويب، واختبارات صريحة لكل من `execFileSync`/`spawn`/`spawnSync` و`AGY_NOTIFY_FORMATTED=1`.

### الجولة 3 — إغلاق `Major 1` والاعتماد النهائي (`--session ses_dabd22016ffe7WioBt8Pp48rsl --agent build`, `137.92s`, `10` أدوات)
- ترقية [`main_js_rewriter.js`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/core/main_js_rewriter.js) إلى `REWRITER_VERSION = 3` بإضافة **Tier 3 Structural Scanner** مبني على `extractBalancedExpr` (`findStructuralSameChatTarget`, `findStructuralCleanTitleTarget`, `findStructuralFocusBypassTarget`).
- إضافة دعم class-field arrow functions في [`structural_scanner.js`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/core/structural_scanner.js)، وتوسيع CSP في [`proxy_runtime.js`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/core/proxy_runtime.js)، وزيادة اختبارات [`js_tests.mjs`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/tests/js_tests.mjs) إلى `13` اختباراً.
- **حكم `Claude Fable 5.2 Max` النهائي:** **`VERDICT: PASS`** مع إثبات تشغيل **`13/13` اختبار Node (`206.05ms`)** + **`3/3` اختبار Python (`1.068s OK`)**.

---

## 3. النشر الفعلي على `Antigravity IDE` والتحقق الحي

- نُفّذ `--restore --apply --test` ثم `--diagnose` عبر [`patch_notifications.py`](file:///D:/SMS/Antigravity-IDE-Notification/notifications/patch_notifications.py):
  - ✅ **`mode=full`** على `Antigravity IDE v2.10.0` (`Runtime Header`, `Windows Transport` runtime hook, `Outer PreFilter`, `Inner Focus Hook`, `Webview Proxy Hook` — و`RTL Patch Intact: YES`).
  - ✅ **`node --check`** على `extension.js`: `Syntax check: OK`.
  - ✅ **إشعار ويندوز حي:** `Toast sent successfully via AppID: Google.AntigravityIDE`.
  - ✅ **ملفات دليل التشغيل داخل `D:\SMS\.Open-Code-InfinAll.ai\تعليمات_التشغيل\`:** مُنشأة ومرتبطة في [`FABLE_COLLAB_LOG.md`](file:///D:/SMS/.Open-Code-InfinAll.ai/FABLE_COLLAB_LOG.md).
