# 🔥 02 — طريقة استخدام `Claude Fable 5.2 (Infinall) Max` والتعاون معه من `Antigravity` أو `OpenCode`

> المرجع العملي لاستخدام موديل **`🔥 Claude Fable 5.2 (Infinall)`** (`infinall/claude-fable-5-2#max`) بالطريقة الصح بدون أخطاء أو تعليق في Windows أو تضخم سياق.

---

## 1. الإعداد والأسماء الرسمية في `OpenCode`

من [`opencode.json`](file:///C:/Users/USER/.config/opencode/opencode.json) و[`infinall_bridge_config.json`](file:///D:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json):
- **اسم المزود في OpenCode:** `infinall` (`Infinall AI (Pure HTTP Pool)`)
- **معرّف الموديل الكامل في CLI:** `infinall/claude-fable-5-2#max`
- **نافذة السياق (`window`):** `128,000` توكن — **الحد الفعلي الصارم على الخادم (`budget / lean_budget`):** **`57,600` توكن** (`~3,142` يستهلكها برومبت المنصة).
- **إعداد المجهود:** مقفول على **`max`** فقط (`reasoningEffort: "max"`).
- **البلجن الحارس:** `infinall-guard` (مثبت عبر Junction في `C:\Users\USER\.config\opencode\plugins\infinall-guard\`) يمنع التكرار اللا نهائي ويعرض كارت الاستعادة إذا تعثر البث.

---

## 2. الاستخدام من واجهة OpenCode Desktop (الاستخدام اليدوي)

1. تأكد إن الكوبري شغال (`http://127.0.0.1:8024/health` يرجع `"status": "ok"`).
2. في شريط الإدخال تحت (زي الصورة):
   - اختر المزود والموديل: **`Infinall AI (Pure HTTP Pool)` / `🔥 Claude Fable 5.2 (Infinall)`**
   - تأكد من وضع التفكير: **`Max`**
3. **متى تختار الـ Agent جوه الواجهة؟**
   - **`Plan`**: للنقاش المعماري (`Co-Design`) أو مراجعة كود بدون لمس ملفات.
   - **`Build`** (أو **`infinall-agent`**): لما تحب فابل يعدّل كود أو يشغّل اختبارات بنفسه.

---

## 3. الاستخدام البرمجي الآمن من Antigravity أو التيرمنال (`opencode-cli.exe`)

### أ) التقاط مسار `opencode-cli.exe` ديناميكياً (ممنوع افتراض وجوده في `PATH`)
```powershell
$ocCli = Get-ChildItem "$env:APPDATA\ai.opencode.desktop\cli\*\opencode-cli.exe", "$env:LOCALAPPDATA\Programs\ai.opencode.desktop\resources\opencode-cli.exe" -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1 -ExpandProperty FullName
```

### ب) قواعد الاستدعاء الحديدية في Windows
1. **إغلاق `stdin` دائماً (`< NUL` في CMD أو `stdin=subprocess.DEVNULL` في Python):** لو نسيته، `opencode-cli.exe` هيعلق للأبد.
2. **ممنوع تمرير `--archived` في الشغل الحقيقي:** استخدم جلسات عادية عشان كل جلسة تظهر قدامك في قائمة **OpenCode Desktop** وتقدر تتابعها وتراجعها.
3. **تحديد `--model infinall/claude-fable-5-2#max` صراحةً:** بدون `--model` هيرجع للوضع الافتراضي في `opencode.json`.
4. **اختيار `--agent` حسب الغرض:**
   - `--agent plan`: للتصميم المشترك (`Co-Design`) أو القراءة والتحليل بدون تعديل.
   - `--agent build`: لما تطلب من فابل يشغّل اختبارات (`shell`) أو يعدّل ملفات. (لو عايز مراجعة + تشغيل اختبارات بدون تعديل ملفات، شغّله بـ `--agent build` واكتبله صراحةً في البرومبت: *"قراءة وتشغيل الاختبارات فقط — ممنوع تعديل أي ملف"*).
5. **لا تحشر ملفات ضخمة في سياق فابل (`57.6K` budget):** لو بتتعامل مع ملف IDE مضغوط حجمه `5MB`، **حذّره صراحةً ما يقرأوش بـ `read`**، وقدّم له فقط الوحدات المعيارية الصغيرة أو مقتطفات محددة.
6. **قيود أدوات OpenCode 2.4.5 على ويندوز:**
   - الـ `shell` بيشتغل بـ **PowerShell 5.1** (اذكرله صراحةً ما يستخدمش `&&` أو `||` ويكتب كل أمر في سطر أو يستخدم `;`).
   - أداة `question` بتُلغى/تعلق في وضع `--auto`، فخليه يرد مباشرة بدون أسئلة تفاعلية.
   - أدوات التعديل المتاحة هنا هي `edit` و`write` (وليس `patch`/`bash`).

### ج) مثال PowerShell جاهز لبدء جلسة واستكمالها
```powershell
# 1. جلسة Co-Design جديدة ظاهرة في OpenCode Desktop:
& $ocCli run --agent plan --model "infinall/claude-fable-5-2#max" --auto --format json --title "Co-Design Session" "رسالتك هنا" < NUL

# 2. استكمال نفس الجلسة (مثلاً للمراجعة وتشغيل الاختبارات بعد التنفيذ):
& $ocCli run --session ses_XXXXXXXX --agent build --model "infinall/claude-fable-5-2#max" --auto --format json "نفذ المراجعة وشغّل الاختبارات بدون تعديل أي ملف" < NUL
```

---

## 4. بروتوكول التعاون الثنائي المعتمد (`Antigravity × Claude Fable 5.2 Max`)

لما تشتغلوا انتوا الاتنين مع بعض على مهمة هندسية مهمة، اعتمدوا الدور ده:

1. **الجولة 1 — Co-Design (`--agent plan`):**
   - Antigravity يفحص القرص والقيود ويبعت ملخص مركز + الأسئلة المفتوحة لـ فابل 5.2.
   - فابل يقرأ الكود المصدري، يحدد الـ `Edge Cases` والـ `Blockers` المحتملة، ويطلع بخطة نقاط واضحة.
2. **الجولة 2 — التنفيذ والاختبار المحلي:**
   - ينفّذ Antigravity التعديلات النظيفة، يكتب الاختبارات للـ `Edge Cases`، ويشغّلها كلها.
3. **الجولة 3 — التفتيش المستقل على نفس الجلسة (`--session <id> --agent build`):**
   - يرجع Antigravity لفابل 5.2 يطلب مراجعة الملفات المعدلة وتشغيل الاختبارات الفعلية بنفسه وإصدار حكم صريح:
     `VERDICT: PASS | PASS_WITH_MAJORS | BLOCK`
4. **الجولة 4 (لو طلع `PASS_WITH_MAJORS` أو `BLOCK`):**
   - يعالج Antigravity كل `Blocker` / `Major` مرصود برقم السطر، ثم يعيد إرسال التعديلات لفابل في نفس الجلسة حتى يصدر **`VERDICT: PASS`** نظيف مدعوم بمخرجات الاختبارات الفعلية.
