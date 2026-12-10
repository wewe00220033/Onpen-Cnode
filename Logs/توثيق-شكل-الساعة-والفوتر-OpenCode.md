# توثيق شكل الساعة والفوتر في OpenCode Desktop (دليل التغيير السريع)

> **الميزة الأساسية:** تغيير شكل الوقت وإظهار/إخفاء `tok/s` يتم **بدون لمس الكود أو إعادة باتش `app.asar`** — فقط بتعديل الإعدادات في [opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json) وإعادة فتح نافذة OpenCode (أو Ctrl+R).

---

## 1) تطور الشكل: كان إيه ← وبقى إيه

1. **الشكل الخام الجديد من OpenCode `2.5.1` (لما الباتش كان متوقفاً):**
   ```text
   💎 Claude Opus 5.5 (Infinall) Max · 1m 26s · 1.5 tok/s
   ```
   *(يظهر مدة الرد وسرعة التوكنات `tok/s` فقط، بدون الساعة الفعلية).*

2. **الشكل المُستعاد الافتراضي بعد الإصلاح (`footer_show_tokens_per_sec: false`, `locale: "ar-EG-u-nu-latn"`):**
   ```text
   💎 Claude Opus 5.5 (Infinall) Max · 1m 26s · 5:34 م
   ```
   *(بدل `1.5 tok/s` تظهر الساعة الفعلية بتوقيت القاهرة 12 ساعة — كما كان في الإصدار السابق قبل تحديث 2.5.1).*

3. **الشكل بالإنجليزي `AM / PM` (`locale: "en-US"`):**
   ```text
   💎 Claude Opus 5.5 (Infinall) Max · 1m 26s · 5:34 PM
   ```

4. **الشكل المدمج — الساعة + `tok/s` معاً (`footer_show_tokens_per_sec: true`):**
   ```text
   💎 Claude Opus 5.5 (Infinall) Max · 1m 26s · 5:34 م · 1.5 tok/s
   ```
   *(أو `5:34 PM · 1.5 tok/s` لو غيرت `locale` إلى `"en-US"`).*

5. **شكل رسالة المستخدم (أعلى اليمين/الفوتر):**
   - يظهر بجانب معلومات الرسالة توقيت الإرسال الفعلي بنفس صيغة `_ocCairoTime`.

---

## 2) إزاي تغيّر الشكل بنفسك في 5 ثواني؟

افتح ملف الإعدادات: [opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json) وانزل عند قسم `"footer"`:

```json
  "footer": {
    "cairo_clock_enabled": true,
    "footer_show_tokens_per_sec": false,
    "timezone": "Africa/Cairo",
    "locale": "ar-EG-u-nu-latn"
  }
```

### خيارات التعديل السريعة:
- **عايز الوقت يظهر `AM / PM` بالإنجليزي بدل `ص / م`؟**
  غيّر `"locale"` إلى `"en-US"`.
- **عايز الوقت `ص / م` بأرقام إنجليزية زي `5:34 م`؟**
  سيب `"locale"` على `"ar-EG-u-nu-latn"`.
- **عايز تشوف سرعة التوكن (`1.5 tok/s`) جنب الساعة؟**
  غيّر `"footer_show_tokens_per_sec"` إلى `true`.
- **عايز تلغي الساعة خالص وترجع لـ `tok/s` فقط؟**
  غيّر `"cairo_clock_enabled"` إلى `false` و`"footer_show_tokens_per_sec"` إلى `true`.

---

## 3) مرجع الكود المسؤول (للمطورين)
- **المصدر الرئيسي للباتش:** `D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py` (`DEFAULT_UI_CONFIG["footer"]`, `HELPERS_JS_TMPL`, و`apply_route_patch`).
- **متى نحتاج إعادة تشغيل الباتش؟** فقط عند نزول تحديث جديد لـ OpenCode Desktop نفسه (عندها `opencode_ui_guard.py` يعيد تطبيقه تلقائياً، أو يُشغَّل `python D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py` أثناء إغلاق OpenCode).
