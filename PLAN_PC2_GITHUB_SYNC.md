# خطة مزامنة الجهاز الثاني والربط التلقائي عبر GitHub (مؤجلة لحين حل مشكلة السياق)
# Plan: PC2 Auto-Sync & Bug Reporting via GitHub (Deferred)

> **الحالة / Status:** محفوظة للمرجع (On Hold) — الأولوية الحالية لحل مشكلة ضغط وفقدان السياق من جذورها.

---

## 1) الهدف / Goal
- **الجهاز الأول (PC 1 — جهاز التطوير الرئيسي):** يرفع التحديثات إلى `https://github.com/wewe00220033/Onpen-Cnode.git` تلقائياً أو بضغطة زر.
- **الجهاز الثاني (PC 2 — بدون حساب GitHub الأساسي):**
  1. يستقبل التحديثات (أوتوماتيك مع إشعار + سكربت يدوي بضغطة زر) بدون المساس بالملفات المحلية (`accounts_infinall.json`, `*.log`, `*.jsonl`).
  2. يرفع تقارير الأعطال واللوجات والسكرين شوتس أوتوماتيكياً مع **تعتيم كامل للأسرار والتوكنات** ليتمكن الجهاز الأول من سحبها.

---

## 2) الطريقة المختارة / Chosen Architecture
- **فرع جانبي مستقل (`pc2-reports` — Orphan Branch):**
  - لا يُدمج أبداً في `main`.
  - الجهاز الثاني يستخدم **Fine-Grained PAT** مقتصر فقط على مستودع `Onpen-Cnode` بصلاحية `Contents: Read & Write` محفوظ في متغير بيئة ويندوز `PC2_REPORT_PAT` (لا يُحفظ في أي ملف كود).
  - بدون حاجة لحساب GitHub ثاني أو Fork أو Pull Requests.

---

## 3) السكربتات المخطط تنفيذها لاحقاً / Planned Scripts

### أ) على الجهاز الأول (PC 1)
1. **تهيئة فرع التقارير مرة واحدة / One-time `pc2-reports` setup:**
   - إنشاء فرع `orphan` باسم `pc2-reports` يحتوي فقط على `README.md` ورفعه على `origin`.
2. **`publish_to_github.bat`:**
   - ينفذ `git add -A`، وإذا وجدت تغييرات يعمل `commit` و`push origin main`.
   - (اختياري) **مراقب خلفية PowerShell (`FileSystemWatcher`)** بـ debounce `30s` يرفع تلقائياً عند التعديل مع استثناء `.git\`, `*.log`, `*.jsonl`, `accounts_infinall.json`.

### ب) على الجهاز الثاني (PC 2)
1. **`sync_pc2.bat` (مزامنة يدوية بضغطة زر):**
   - `git fetch origin main` + فحص الملفات المتغيرة (`git diff --name-only HEAD origin/main`).
   - التحديث عبر `git merge --ff-only origin/main` (آمن: لا يمس الملفات الـ `.gitignore`d، ويوقف لو في تعارض محلي).
   - إذا تغيّرت ملفات الجسر (`infinall_opencode_bridge.py`, `infinall_runtime\*.py`, `plugin\*`) يعيد تشغيل البريدج `:8024` تلقائياً (`stop_infinall_bridge.bat` ثم `start_infinall_bridge.bat`).
   - (اختياري) **مراقب خلفية PowerShell** يفحص كل `60` ثانية ويعرض نافذة إشعار Windows إذا نزل تحديث جديد.
2. **`report_from_pc2.bat` + `report_from_pc2.py` (رفع الأعطال واللوجات بضغطة زر):**
   - قراءة آخر `150` سطر من `infinall_bridge.log` وتمريرها على `redact_secrets()` + `mask_token()` + `mask_email()` + حذف أسطر `access_token` / `refresh_token` / `cookie` / `JWT`.
   - أخذ لقطة من `GET http://127.0.0.1:8024/health` + مخرجات `python infinall_chat.py --diagnostics` (مع `stdin=DEVNULL`).
   - (اختياري مع `--screenshot`) التقاط صورة للشاشة كـ PNG.
   - استخدام `git worktree` لرفع المجلد `reports/YYYY-MM-DD_HHMMSS/` إلى فرع `pc2-reports` باستخدام `PC2_REPORT_PAT` دون مقاطعة `main`.
