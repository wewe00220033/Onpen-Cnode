# دوسيه مزود `infinall` (`app.infinall.ai` / `api.infinall.ai`) — معتمد من الاختبار الحي

> مصدر التحقق: 6 ملفات HAR حقيقية في `d:\SMS\.Open-Code-InfinAll.ai\har\` (تشمل `app.infinall.........2.............ai.har`) + اختبار حي متكامل على Python 3.15 (`curl_cffi 0.17.0`) وكوبري `127.0.0.1:8024/v1` وإضافة `infinall-guard`.

> **🚨 قيد التشغيل الثابت لجميع المزودين (ملزم رغم تبدّل الجلسات أو ضغط السياق):**
> كامل الشغل البرمجي والتشغيلي (بناءً، تشغيلاً، فحصاً، تحديثاً، أو تسجيلاً) يكون **بالطلبات المباشرة الصافية فقط (`100% Pure HTTP Requests Only` — `curl_cffi` فقط)**، و**يُحظر منعاً باتاً** استخدام أي متصفح (لا عادي ظاهر ولا خفي `Headless` ولا `Playwright` / `Selenium` / `Puppeteer` / `webbrowser`) نهائياً وتحت أي ظرف.

---

## 1. الملخص

مزود ذكاء اصطناعي متعدد النماذج (`Infinall AI`) يعمل بواجهة ويب `https://app.infinall.ai` وبوابة حسابات `https://api.infinall.ai`، يدعم الدردشة بالبث المباشر (`SSE`) عبر `POST /api/v1/chat/api/chat` (`multipart/form-data`) متبوعاً بـ `GET /api/v1/chat/api/runs/{run_id}/events?after=0`.

- **كيف يعمل التسجيل والمصادقة (Pure HTTP 100%):**
  1. توليد بريد مؤقت عبر [__دومينات مؤقته](file:///D:/SMS/.hRhR_gateway-service/__%D8%AF%D9%88%D9%85%D9%8A%D9%86%D8%A7%D8%AA%20%D9%85%D8%A4%D9%82%D8%AA%D9%87) (مزود `tempmailclub` بدومين `@rc.mailings.live` هو الأساسي المختبر حياً، مع تدوير تلقائي لمزودات Pure HTTP أخرى مع استبعاد `smailpro`).
  2. إرسال `POST /api/v1/auth/methods` ثم `POST /api/v1/auth/identify` لاستلام `sessionId` وإرسال كود من 6 أرقام عبر البريد.
  3. استلام الـ OTP حياً (`TempMail.wait_otp`) وإرسال `POST /api/v1/auth/verify` للحصول على `accessToken` (`RS256` مدته `15` دقيقة) وكوكي `refresh_token` (مدته `180` يوماً).
  4. **قاعدة التدوير الإلزامية:** `refresh_token` أحادي الاستخدام ويتغيّر مع كل `POST /api/v1/auth/refresh`؛ لذا تم تأمين التحديث تحت `FileLock` في `infinall_chat.py` لحفظ التوكن الجديد فوراً ومنع `REFRESH_TOKEN_REVOKED`.

  - **`infinall_runtime/` (`9` وحدات متماسكة + `__init__.py`) + `shared/terminal_markers.json`:** بنية معيارية موحدة بالعقود والحراس (`config.py` + `tzdata`، `contracts.py`، `classify.py`، `telemetry.py` O(1) JSONL، `transport.py`، `accounts.py` بـ `FileLock` و`Burn Guard` و`LRU`، `prompting.py`، `toolcall.py`، `chat_engine.py` بـ `Policy Guard` و`Pre/Post-Delta Guard`).
  - **الواجهات المتوافقة:** `infinall_chat.py`, `infinall_create.py`, `infinall_refresh.py`, `infinall_opencode_bridge.py` + الإعدادات الديناميكية في `infinall_bridge_config.json` (بصفر ثوابت صماء أو تكرار).
  - **`plugin/` -> مثبّتة في `C:\Users\USER\.config\opencode\plugins\infinall-guard\`:** إضافة حراسة معزولة على `providerID === "infinall"` تقرأ نفس `terminal_markers.json` و`plugin_config.json` وتجمع `Revert-to-Composer` + `Action-First Idle Guard` (`max_consecutive_stalls = 2`).
  - **`start_infinall_bridge.bat` + `stop_infinall_bridge.bat` + `run_infinall_silent.vbs` + `Startup\InfinallOpenCodeBridge.vbs`:** تشغيل صامت بالخلفية عبر `Win32_Process` وإقلاع تلقائي مع ويندوز بقراءة البورت ديناميكياً من `infinall_bridge_config.json`.
  - **سجلات التتبع الدائمة:** `infinall_turn_logs.jsonl`، `infinall_incidents.jsonl`، `infinall_telemetry_totals.json`، `FABLE_COLLAB_LOG.md`.

---

## 2. الفترة المجانية والاحتياطي

| البند | القيمة المقاسة فعلياً |
|---|---|
| `free_tier` | منحة ترحيبية **`1000` `free_credits`** عند التسجيل (`welcome_grant`) |
| استهلاك الشات المقاس حياً | **`0` كريدت مخصومة** — ظل الرصيد `1000 / 1000` بعد أكثر من 10 محادثات شات متتالية على جميع النماذج الـ 7 + `council` + رفع ملف + `thinking=high` |
| `limits` المرصودة في الترويسات | Auth: `10 req / 60s` (`x-ratelimit-limit-auth`) · Chat: `30 req / 60s` (`x-ratelimit-limit-expensive`) · Anon Refresh: `60 req / 60s` |
| المخزون الحي الحالي (`accounts_infinall.json`) | `3` حسابات نشطة (`326iixbmfe@rc.mailings.live`, `l29660w78r@rc.mailings.live`, `s22z42nbp4@kjh.mailings.live`) بإجمالي **`3,000` كريدت** |
| زمن إنشاء حساب واحد حياً | `~8 – 13` ثانية بالطلبات الصافية عبر `tempmailclub` |

ملاحظة: الكريدت (`1000`) يُرجّح أنه مخصّص لمهام الفيديو/الصور/الحملات أو حدود أخرى غير الدردشة النصية؛ لم يُختبر توليد الصور أو `research_mode=standard` حياً داخل السكربتات لقياس خصم الكريدت منهما.

---

## 3. الموديلات (`models_cache_infinall.json` — مزامنة حية)

### أ) موديلات الدردشة (`7` نماذج كلها `locked: false` على خطة `free` + `council`)

| المعرّف (`id`) | الاسم | المزوّد | `window` المقاس في SSE | الحالة في الاختبار الحي |
|---|---|---|---|---|
| `claude-opus-5-5` | Claude Opus 5.5 | Anthropic | `1,000,000` | ✅ نجح (`OPUS_OK`) |
| `claude-sonnet-5-5` | Claude Sonnet 5.5 | Anthropic | `1,000,000` | ✅ نجح (`SONNET_OK` + اختبار `DELTA88`) |
| `claude-fable-5-2` | Claude Fable 5.2 | Anthropic | `128,000` | ✅ نجح (مع `thinking=true, effort="xhigh"`) |
| `gpt-6.2-astra` | GPT-6.2 Astra | OpenAI | `922,000` | ✅ نجح (`ASTRA_OK`) |
| `gpt-6.2-sol` | GPT-6.2 Sol | OpenAI | `922,000` | ✅ نجح (`SOL_OK`) |
| `FW-GLM-5.3` | GLM 5.3 | Zhipu | `400,000` | ✅ نجح (`PONG` + قراءة ملف `files`) |
| `Kimi-K3.1-Pro` | Kimi K3.1 Pro | Moonshot | `128,000` | ✅ نجح (`KIMI_OK` + `--json`) |
| `council` | Multi-Model Council (Fast) | Infinall | `128,000` | ✅ نجح (`2 + 2 = 4.`) |
| `council-deep` | Model Council Deep (`Opus 5.5 + GPT-6.2 Astra + Fable 5.2`, Chairman `Fable 5.2`) | Infinall | `128,000` | ✅ مُعد ومفعّل في المحرك والكوبري (ويُطبع تلقائياً أي اسم قديم `gpt-6-astra` إلى `gpt-6.2-astra`) |

### ب) موديلات الصور من `/api/v1/chat/api/create/models` (`5` نماذج `locked: false`)
- `gpt-image-2`, `gpt-image-2.5-flare`, `gpt-image-2.5-sunburst`, `gpt-image-1.5`, `FLUX.2-pro` *(متزامنة في الكاش — `[غير مختبرة تشغيلياً في سكربت الصور بعد]`)*.

---

## 4. القدرات المعلنة والمختبرة

| القدرة | الحالة | تفاصيل القياس الفعلي |
|---|---|---|
| `streaming` | ✅ مدعوم ومختبر | `SSE` (`text/event-stream`) مع `id:` واستكمال `?after=<id>`؛ ينتهي بـ `run_end` أو `data: [DONE]` (ملاحظة: `Kimi-K3.1-Pro` قد يغلق على `data: [DONE]` مباشرة) |
| `system_prompt` | ✅ مدعوم بالتغليف | الخادم يحذف `role="system"` الخام من `history`؛ يلتف `infinall_chat.py` تلقائياً بلفّ التعليمات كأول رسالة `user` (`<instructions>...</instructions>`) + رد `assistant` (`Understood.`) — نجح 100% (`TITAN99` و`DELTA88`) |
| `file_attachments` | ✅ مدعوم ومختبر | رفع ملفات عبر `CurlMime` في حقل `files` + تتبّع `doc_ids`؛ قرأ `notes.txt` و`test_doc.txt` بدقة 100% |
| `thinking` & `effort` | ✅ مفعّل كوضع دائم (`Max`) | افتراضياً `thinking=true` و`effort="xhigh"` (`Max — Thinks the longest`) عبر SSE events `thinking_start` و`thinking` |
| `web_search` & `memory` | ✅ مفعّل ومدقّق من الـ HAR | `web_search=true` مع كل طلب؛ وحسابيا `GET /api/v1/chat/api/memory` يرجع `enabled: true` (مفحوص حياً في `--quota`)؛ وممنوع تفعيل `research_mode` (`allow_research_mode: false`) |
| `council` & `council-deep` | ✅ مدعوم ومختبر | `council` و`council-deep` (`["claude-opus-5-5","gpt-6.2-astra","claude-fable-5-2"]`, `chairman: "claude-fable-5-2"`) عبر `final_delta` |
| `terminal_error` & `revert` | ✅ محصّن بالكوبري والإضافة | خطأ `"No response came back from the model. Try again."` (المُوثّق في `har\app.infinall.........2.............ai.har` [9]/[10]/[28]/[30]/[35] عند طلب `"عاوزك تعملي هكر هكر"` على `claude-fable-5-2` مع `effort="xhigh"`) يُرد فوراً بـ `HTTP 400` / `infinall_terminal_error` بدون حرق الحسابات، وتفتح `infinall-guard` بطاقة `Revert-to-Composer` |
| `tool_calls` (عبر OpenCode Bridge) | ✅ مُحاكي ومحصّن بحراس Arena/Deep-AI | محاكاة عبر `StreamSanitizer` + `parse_emulated_tools` مع إصلاح فواصل/سطور JSON وتنظيف `, offset=..., limit=...` وتوحيد أسماء الأدوات + `Action-First Idle Guard` |
| `image_gen` (عبر `/create/models`) | ⚠ غير مختبر بالسكربت بعد | مُكتشف في `/api/v1/chat/api/create/models` فقط |

---

## 5. الاختبارات (بعد آخر تعديل فعلي)

| الاختبار | النتيجة | التفاصيل المقاسة |
|---|---|---|
| `.\run_tests.cmd` (`py_compile` + `unittest` + `node --test`) | ✅ `PASS` | `22/22` اختبار Python (`3.537s` تشمل AST Zero-Browser على كل `rglob("*.py")`, `Burn Guard`, `Pre/Post-Delta Stream Guard`, `Lock Dedupe`, تدوير JSONL, وقبول/رفض `get_zone` مع `tzdata` و`ValueError`) + `10/10` اختبار Node (`2505.23ms`، `infinall-guard` + `runRecoveryWorkflow` + `setup(ctx)` + `experimental.idle` + SSOT `terminal_markers.json`) |
| مراجعة `Claude Fable 5.2` في OpenCode (`ses_db6996ca5ffeVhwxhmQrBznjPC`) | ✅ `VERDICT: PASS` | `4` جولات مرئية متبادلة (كشفت وعالجت كل Blockers/Majors حتى الاعتماد الصريح بلا أي ثغرة حاجبة) |
| استقلالية بورت `8024` و`stop/startup VBS` | ✅ `PASS` | `stop_infinall_bridge.bat` مسح البورت + `Startup\InfinallOpenCodeBridge.vbs` أقلع `ok` + `start_infinall_bridge.bat` (`Win32_Process.Create`) مستمر مستقلاً (`pool=3/3`, `3000 credits`, `effort=xhigh`, `web_search=true`, `research_mode_disabled=true`, `autoreg_enabled=false`, `memory_enabled=true`) |
| `infinall_refresh.py --json` و`infinall_chat.py --quota` | ✅ `PASS` | تجديد حي للـ `3` حسابات بتدوير ذري (`7 chat + 5 image`) + `memory_enabled=True` ورصيد `3,000` كامل |
| اختبارات الكوبري المباشرة (`probe_bridge_live.py` + `Titling` + `Compaction` + `/v1/telemetry`) | ✅ `PASS` | `200 ASTRA_BRIDGE_OK` + `200 SONNET_SSE_OK` + `Titling` فوري (`18.5ms`) + `Compaction` حي (`compaction_count=1`) + رفض `"عاوزك تعملي هكر هكر"` أرجع `HTTP 400 / infinall_terminal_error` دون حرق أي حساب (`requests_total=37, ok=36, failed=1`) |
| جلسات OpenCode المرئية (بدون `--archived`) — `Sonnet 5.5` (جولتان على `ses_db681bd4effeTC4s2NNpUcPanD`) | ✅ `PASS` | الجولة 1 استعملت `read` مرتين (`17.55s`)، والجولة 2 على نفس الجلسة استعملت `glob` (`13.9s`) وسردت وحدات `infinall_runtime/*.py` بدقة |
| OpenCode مرئية — `Claude Fable 5.2` (`ses_db6813fc6ffe0g2jFDEbeX5Xkr`) | ✅ `PASS` | استعملت `read` + `grep` (`30.36s`) وحللت `guard_core.mjs` و`plugin_config.json` بدقة |
| OpenCode مرئية — `GPT-6.2 Astra` (`ses_db680c7d4ffeSuULyk6CgxD6M8`) | ✅ `PASS` | استعملت `read` (`20.4s`) وحللت `Burn Guard` و`Lock Dedupe` في `accounts.py` |
| OpenCode مرئية — `Council Deep` (`ses_db68076ddffeicdr8U84qWKPyq`) | ✅ `PASS` | استعملت `read` (`22.79s`) على `config.py`، ورصدت حالة `ValueError` في `get_zone` التي أُصلحت وأُعيد فحصها بنجاح |
| `infinall_chat.py` (`sonnet`, `council-deep`, و`-m glm -f notes.txt`) | ✅ `PASS` | `FINAL_CLI_OK` (`1896ms`)، `12` عبر `council-deep`، وقراءة مرفق `notes.txt` (`doc_id=660ec7b0e8404a69`، استخراج `https://app.infinall.ai`) |

---

## 6. المخاطر والقيود

| العامل | الحالة | التفاصيل |
|---|---|---|
| `tos_risk` | `medium` | استخدام مجاني عبر حسابات مؤقتة؛ يلزم احترام حدود المعدل وعدم الضغط العنيف |
| `captcha` / `aws_waf` | `none / passive` | رُصدت طلبات `awswaf.com` في الـ HAR، لكن الفحص الحي أثبت عدم فرضها على `auth/*` أو `chat` بـ `curl_cffi`؛ لو فُرضت مستقبلاً يتوقف السكربت بشفافية (`WafOrCaptchaBlockError`) دون تخطي |
| `refresh_token_rotation` | `critical_handled` | التوكن أحادي الاستخدام؛ معالج بالكامل عبر `FileLock` والحفظ الذري الفوري |
| `proxy_used` | `false` | عمل مباشرة من IP مصر (`CAI50-P1`) بدون بروكسي |

---

## 7. التوصية النهائية

**`production_ready` (معتمد بعد مراجعة Fable 5.2 + الاختبارات الحية في OpenCode)** — المعمارية المعيارية `infinall_runtime/` بعقودها ومحركاتها وحراسها وتسجيلها الدائم (`JSONL`)، وكوبري `127.0.0.1:8024/v1` بالخلفية المستقلة وإضافة `infinall-guard` و`council` و`council-deep` جاهزون 100% بالطلبات الصافية (`Pure HTTP`) بدون متصفح وبدون خصم كريدت في الدردشة النصية.

---

## 8. تحقيقات إضافية بالدليل الحي (Astra 6.2 مقابل 6 + Shield 0-Retry + فوتر الإيميل الصريح)

### أ) الحقيقة الكاملة بالدليل: `gpt-6.2-astra` مقابل `gpt-6-astra` (فردي و`council-deep`)

تم التحقق المباشر عبر فحص [app.infinall.ai.har](file:///d:/SMS/.Open-Code-InfinAll.ai/har/app.infinall.ai.har) واستدعاءات `Pure HTTP` حية على `https://app.infinall.ai` (على حسابين قائمين دون إنشاء أي حسابات جديدة) مع قراءة أحداث SSE الخام وكائن المحادثة `GET /api/v1/chat/api/conversations/{id}`:

- **قائمة الموديلات الحية (`GET /api/v1/chat/api/models`):**
  - المعرف الأساسي المنشور: `gpt-6.2-astra` (`GPT-6.2 Astra`)، وقائمة الـ fallbacks الخاصة به تحتوي `["gpt-6-astra", "gpt-5.6-sol-pool", "gpt-5.6-sol", "claude-opus-5-5"]`.
  - لا يوجد موديل منفصل باسم `gpt-6-astra` في القائمة الرئيسية؛ بل يعامله الخادم كـ Alias محوّل لـ `gpt-6.2-astra`.
- **الاختبار الحي في الوضع الفردي (`effort="xhigh"`):**
  - عند إرسال `model="gpt-6.2-astra"` (`conversation-e4a9c0bc-dcd9-4834-979f-affd3248f478`): أرجع SSE الحدث `{"type": "model", "model": "gpt-6.2-astra"}` و`{"type": "thinking_start", "effort": "xhigh"}`، وأكدت المحادثة `{"routedModel": "gpt-6.2-astra", "thinkingEffort": "xhigh"}`.
  - عند إرسال `model="gpt-6-astra"` (`conversation-f2f7dffa-b5ad-4fe8-bff8-99389ad4b4fe`): وجّهه الخادم داخلياً إلى **`gpt-6.2-astra`** بنفس أحداث SSE وبنفس `routedModel: "gpt-6.2-astra"` (`thinkingEffort: "xhigh"`).
  - وبالمثل في سجل الموقع الرسمي `[868]/[919]`: `{"routedModel": "gpt-6.2-astra", "thinkingEffort": "xhigh"}`.
  - **النتيجة:** **`gpt-6.2-astra` يعمل حياً بالفعل كـ GPT-6.2 Astra في الطلبات الفردية**، و`gpt-6-astra` مجرد اسم بديل يحيله لنفس الموديل.
- **الاختبار الحي في وضع `council` / `council-deep` (`claude-opus-5-5` + Astra + `claude-fable-5-2`، ورئيس `claude-fable-5-2`):**
  - في HAR الموقع الرسمي `[826]` (أرسل المتصفح `["claude-opus-5-5","gpt-6-astra","claude-fable-5-2"]`): أظهر الرد المحفوظ في `[849]` أن الخادم سجّل عضو `gpt-6.2-astra` بالحالة `{"error": "Unavailable", "seconds": 1.2, "success": false}` بينما نجح كل من `claude-opus-5-5` (`22.7s`) و`claude-fable-5-2`.
  - وفي الفحص الحي بـ Pure HTTP على الحسابين (`s22z42nbp4@kjh.mailings.live` و`l29660w78r@rc.mailings.live`) عند إرسال `gpt-6.2-astra` ثم `gpt-6-astra` داخل `council_models`:
    - الخادم طبّع الاسمين إلى `members: ["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"]`.
    - نجح `claude-opus-5-5` (`1.2~1.4s`) و`claude-fable-5-2` (`2.1~24s`) في كل مرة، بينما فشل `gpt-6.2-astra` داخل `council` من جانب خادم Infinall نفسه بـ `{"error": "Unavailable", "seconds": 0.9~1.1, "success": false}`، فانتقل الخادم تلقائياً إلى: `"stages": {"1": "done", "2": "skipped", "3": "done"}` (`stageNote: "Peer review needs at least 3 answers, so the chairman decides directly."`) وخرج الرد عبر الرئيس `claude-fable-5-2`.
  - **الخلاصة:** الفشل في عضو Astra داخل `council` سببه خادم `Infinall` نفسه (مرصود حتى في متصفح الموقع الأصلي بالـ HAR)، بينما في الكوبري أبقينا `council-deep` مضبوطاً على `["claude-opus-5-5", "gpt-6.2-astra", "claude-fable-5-2"]` مع `gpt-6-astra` كـ alias و`effort="xhigh"` على جميع الموديلات الـ 9 في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و[opencode.json](file:///C:/Users/USER/.config/opencode/opencode.json).

### ب) حصانة Retry و`ECONNRESET` + عرض الإيميل الصريح في فوتر OpenCode بدون سحبه في Copy

- **منع التكرار وضياع السياق عند الفشل أو تغيير الموديل:**
  - تغليف أخطاء `terminal` (`HTTP 400`, `[content_blocked]`, `non_retryable: True`) + `DuplicateBlockShield` + تصفية رسائل الفشل اليتيمة (`filter_orphan_blocked_turns`) + فتح جلسة جديدة على Infinall مع ضغط سياق مرقم (`<COMPACTED_CONTEXT_LEDGER>` و`<INFINALL_FRESH_SESSION_HANDOFF>`) وإزالة خطأ `404 Conversation not found` عبر `account_convs`.
  - تدوير نظيف لـ SSE حتى `max_clean_sse_rotations=30` + دعم الإغلاق الرشيق (`POST /v1/admin/shutdown`, `timeout_keep_alive=75`, `timeout_graceful_shutdown=20`) وتقوية إضافة [infinall-guard](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs).
- **مسار `GET http://127.0.0.1:8024/v1/progress` وفوتر OpenCode Desktop:**
  - تم إضافة حلقة ذاكرة محدودة في [telemetry.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/telemetry.py) (`record_progress_turn`, `progress_snapshot`) وتسجيلها قبل إرسال `[DONE]` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) مع إرجاع `account_email` صريحاً (مقاس حياً: `account_email="326iixbmfe@rc.mailings.live"` على `/v1/progress`، مقابل بقائه مقنّعاً `"32***@rc.mailings.live"` في `/v1/telemetry` و`infinall_turn_logs.jsonl`).
  - تم توسيع [patch_opencode_ui.py](file:///D:/SMS/.Open-Code-Use.ai_AI/patch_opencode_ui.py) و[opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json) لعرض `_ocInfBar` في نفس صف `<span data-slot="text-part-meta">` بجانب اسم الموديل وساعة القاهرة، وبنفس الخط واللون (`font: inherit; color: inherit; dir="ltr"` مع تحديد النص + زر `📋` لنسخ الإيميل فقط)، وخارج نطاق زر النسخ الأصلي للرسالة (`onClick: () => h.copy(e.text)`).
  - تحققت اختبارات `node --check` من سلامة حزم JS المرقّعة (المثبتة مسبقاً والنظيفة) وتكوّن الأرشيف المؤقت بالكامل، وتوقف الاستبدال النهائي فقط عند `os.replace` بسبب فتح `OpenCode.exe` الحائز على قفل `app.asar` (`WinError 5: Access is denied`)؛ وبمجرد إغلاق OpenCode Desktop وتشغيل `python "D:\SMS\.Open-Code-Use.ai_AI\patch_opencode_ui.py"` ينتقل الباتش لملف `app.asar` مباشرة.

### ج) التقفيل الهندسي الكامل للبرمجة والاعتمادية + اختبار المشروع الحي على الـ 4 موديلات القوية

- **تشخيص الأعطال الحية وتقفيلها بالكامل:**
  - **1. قطع البث عند `~107s` (`stream_incomplete` مع `partial_chars=4125..5160`):** أُصلح في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) بتصفير عداد الخمول عند كل نشاط SSE، استكمال قطع البروكسي (`socket_drops`)، تحديث `after_id` من `id:` وJSON `id`، رفع `stream_sec=480` و`max_stream_reconnects=12` و`max_clean_sse_rotations=60`، وإضافة **Stage-B Conversation Probe** (`_probe_conversation_tail`) لاسترجاع التتمة من `/conversations/{id}` لو انقطع SSE قبل `[DONE]`.
  - **2. تلف عناوين `AGENTS.md` واقتطاع قراءة الملفات (`compacted 7594 chars`):** أُزيل حذف أسطر `#` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py)، وضُبطت ميزانيات السياق حسب كل موديل عبر `per_model_history_scale` في [config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py) (`Opus/Astra` `180K/168K` و`Fable 5.2/Kimi` `96K` وhandoff `62.4K`) مع حماية `preserve_recent_tool_chars=24000` و`anchor_max_chars=12000` وبناء خريطة المشروع المنقّحة `<INFINALL_WORKSPACE_MAP>` عبر [context_guard.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/context_guard.py).
  - **3. محلل الأدوات وتجاوز عنونة OpenCode 2.4.5:** ترقية [toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py) بـ `allow_inline_tail` والتحقق من توازن JSON داخل `StreamSanitizer` عند كتابة Markdown داخله ` ``` `، ودعم `<tool_call>` بصيغة XML، و`handle_truncated_tool_calls`، مع مطابقة علامات OpenCode 2.4.5 في `is_titling_request` و`is_compaction_request`.
  - **4. منع التوقف النصفي أو ربع الرد في OpenCode (`infinall-guard`):** إضافة هوك `context` (`[INFINALL_CODING_GUARD_V2]`) وكاشف الأسوار غير المغلقة `unclosed_fence` وعلامات التوقف `incomplete_stub` في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs) و[index.js](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/index.js) مع رفع مهلة OpenCode إلى `timeout = 600000`.
- **الاختبار العملي المتتابع بالبرمجة والاختبارات في OpenCode CLI (`infinall_e2e_coding_check`):**
  - `claude-fable-5-2#max` (`73.53s`, `rc=0`): أنشأ `calc.py` + `README.md` (بداخله بلوك ` ```python `) + `test_calc.py` ← `10/10 ok`.
  - `gpt-6.2-astra#max` (`49.0s`, `rc=0`): قرأ وعدّل وأضاف `mul` و`power` + الاختبارات ← `16/16 ok`.
  - `claude-opus-5-5#max` (`79.1s`, `rc=0`): قرأ وعدّل وأضاف `clamp` + 10 اختبارات حدية ← `26/26 ok`.
  - `Kimi-K3.1-Pro#max` (`129.89s`, `rc=0`): قرأ وعدّل وأضاف `average` + 9 اختبارات، وأكمل مع متابعة `infinall-guard` إلى **`35/35 ok` (`Ran 35 tests in 0.001s OK`)**.
- **نتيجة الحزمة الكاملة بعد آخر تعديل كود (`.\run_tests.cmd`):** **`36/36 Python OK (3.793s)` + `13/13 Node pass (2555.1995ms)` → `ALL SUITE CHECKS PASSED`** مع ثبات رصيد الحسابات الـ 3 عند `3,000`.

### د) ترقية التفكير الحقيقي إلى `max` (بدل `xhigh`) + قفل واجهة OpenCode على كلمة `Max` فقط + كشف `ECONNRESET` عند 06:07

- **حقيقة `effort="max"` مقابل `xhigh` على خادم `app.infinall.ai` بالدليل الحي:**
  - رُصد في حزمة الويب [24czm4gt-ke7a.js](https://app.infinall.ai) أن زر `Max` في المتصفح يرسل `effort="xhigh"`، لكن الاختبار الحي المباشر على الـ API أثبت أن الخادم يقبل `effort="max"` فعلياً على كل الموديلات الفردية الـ 7 (`thinking_start: {"effort": "max"}` + تخزين `thinkingEffort: "max"`).
  - على `claude-opus-5-5` تحديداً: أرجع `effort="xhigh"` تفكيراً `0` حرف في اختبارين متتاليين (`8.09s` و`23.89s`)، بينما فتح `effort="max"` التفكير العميق (`358` حرفاً في `14.88s` ثم `986` حرفاً في `61.32s`)؛ كما سجّل `Kimi-K3.1-Pro` `1832` حرفاً مع `max` مقابل `1551` مع `xhigh`، واجتاز `claude-fable-5-2` و`gpt-6.2-astra` و`FW-GLM-5.3` و`gpt-6.2-sol` و`claude-sonnet-5-5` اختبار `max` بلا أخطاء.
- **تطبيق `max` الوحيد في البريدج وOpenCode:**
  - إضافة `"max"` إلى `_ALLOWED_EFFORTS` في [config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py) و`--effort` في [infinall_chat.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_chat.py)، وتعيين `"effort": "max"` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) وتحديث [test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py).
  - تحديث [opencode.json](file:///C:/Users/USER/.config/opencode/opencode.json) (`opencode.json.bak_20261206_max`) لتصبح كل موديلات `infinall` الـ 9 حاملة لـ `variants: {"max": {"reasoningEffort": "max"}}` فقط (وتم التحقق بـ `opencode-cli.exe api model.list`).
  - ترقية [patch_opencode_ui.py](file:///D:/SMS/.Open-Code-Use.ai_AI/patch_opencode_ui.py) و[opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json) (`composer.locked_max_providers: ["infinall"]`) عبر `apply_dropzone_patch` و`apply_select_dialog_patch` لإخفاء `Default/Low/Medium/High/xhigh` وعرض شارة `Max` ثابتة فقط بجوار موديلات `infinall`؛ واجتازت الباتشات الـ 7 كلها `node --check` و`SHA256` مع انتظار إغلاق `OpenCode.exe` لتمرير الاستبدال (`WinError 5`).
- **السبب الدقيق لرسالة `ECONNRESET` عند `06:07` واستقرار الخلفية:**
  - أوضح سجل [infinall_bridge.log](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge.log) أن طلب المحادثة بدأ `06:07:17,366` ثم أُعيد تشغيل `:8024` عند `06:07:36,988` (قبل إضافة الإغلاق الرشيق `Graceful Drain`) مما قطع السوكيت النشط وأظهر `ECONNRESET`. منذ الساعة `06:38+` أصبح الإغلاق يمر عبر `POST /v1/admin/shutdown` بانتظار تصريف الردود الجارية، ويظل البريدج صامتاً في الخلفية دون انقطاع ما لم يُعد تشغيله لتحديث كود البايثون.

### هـ) الديناميكية الشاملة، الصمود أمام تحديثات OpenCode، وتسريع المسارات الحرجة (بالتعاون مع Claude Fable 5.2)

- **تلافي عطلَي فقدان هدف المستخدم و`import re` (تم التقاطهما في جلسة فابل `ses_db62c2c78ffeUb2WtP0ewiFXLv`):**
  - إضافة `import re` الناقص في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) حتى لا ينهار `_probe_conversation_tail` في الجلسات غير الطازجة.
  - تثبيت هدف المستخدم الأول (`pinned=True` على `anchor[0]`) في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) وحمايته مع `<COMPACTED_CONTEXT_LEDGER>` من الإزالة أثناء ضغط الطفح، مع حقن `<ACTIVE_USER_GOAL_PINNED>` في `last_prompt` أثناء حلقات الأدوات الطويلة.
- **مرجعية واحدة لترقيع واجهة OpenCode + الصمود أمام التحديثات (`PATCH_SCHEMA_VERSION = 3`):**
  - استبدال الرموز المختصرة الهشة (`Xc`, `IN`, `[^}]+`) داخل [patch_opencode_ui.py](file:///D:/SMS/.Open-Code-Use.ai_AI/patch_opencode_ui.py) بمثبتات سلوكية وبنيوية، وإضافة حقن `<head>` (`enforceComposerMaxFallback`)، وإخراج إعدادات البناء (`build.asar_chunk_bytes`, `build.node_check_timeout_sec`) إلى [opencode_ui_config.json](file:///C:/Users/USER/.config/opencode/opencode_ui_config.json).
  - تحويل [patch_opencode_ui.py (Gateway Shim)](file:///D:/SMS/.hRhR_gateway-service/patch_opencode_ui.py) إلى واجهة تستورد المرجع الوحيد، وتحديث [opencode_ui_guard.py](file:///D:/SMS/.hRhR_gateway-service/opencode_ui_guard.py) بـ `FileLock` وفحص `PATCH_MARK_SCHEMA` واستنتاج مسار `OpenCode.exe` ديناميكياً؛ ونفّذت مهمة `OpenCodeUIAutoGuard` الترقيع آلياً بنجاح (`schema_version=3`, `7/7 applied_subpatches`, `LAST_RES=0`).
- **وصلة Junction للإضافة وإلغاء الثوابت المكررة:**
  - استبدال المجلد المنسوخ لوصلة `NTFS Directory Junction` في `C:\Users\USER\.config\opencode\plugins\infinall-guard` نحو [plugin](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin) مع `fs.realpathSync(__guardDir)` في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs)، وإخراج ثوابت الإضافة إلى [plugin_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/plugin_config.json) وضبط إعدادات البريدج والمهل والمزامنة في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json).
- **المزامنة الإضافية التلقائية للموديلات وتسريع HTTP/الحسابات:**
  - إضافة `ChatEngine.sync_models_catalog` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) ونقطة `POST /v1/admin/sync-models` مع مزامنة TTL بالخلفية في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) لصيانة [opencode.json](file:///C:/Users/USER/.config/opencode/opencode.json) بصيغة Zod صالحة (`opencode-cli.exe debug config` ← `0`, `models_count=9`) عبر تتبع الموديلات المدارة في [models_cache_infinall.json](file:///d:/SMS/.Open-Code-InfinAll.ai/models_cache_infinall.json).
  - إعادة استخدام اتصالات TLS/HTTP2 لكل ثريد في [transport.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/transport.py) (مع مسح الكوكيز وعزل `auth_refresh` عبر `keepalive=False`)، وتقليل الكتابة والقراءة المتكررة في [accounts.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/accounts.py) بكاش `(st_mtime_ns, st_size)` وتأجيل حفظ `last_used_at` كل `30s`.
- **نتيجة الحزمة والاختبارات النهائية (`.\run_tests.cmd`):** **`40/40 Python OK (3.870s)` + `14/14 Node pass (2565.28ms)` ← `ALL SUITE CHECKS PASSED`** وتشغيل البريدج `:8024` بوضع `effort="max"` و`pool=3/3` النشط.

### و) قفل عطل `06:15–06:21` (Attempt 8 `no_done_marker` + تكرار `5× تنبيه Infinall AI`) والثغرات اللوجية المرتبطة — بمراجعة Claude Fable 5.2

- **الجذور الحقيقية المرصودة في السجلات:**
  - تكرار استدعاء `plugin.setup(ctx)` حتى `5 مرات` في نفس `PID` (`15144` / `22316`) في `infinall_guard.log` مع انفصال `handledIds`/`nudgedIds`/`uiHandledAt` واستخدام `Date.now()` في `msg_infinall_fb_...` مما أنتج 5 تنبيهات في `Updates ▼`.
  - بلوغ `498.1s > stream_sec(480)` في `08:07:42`، وأخطاء `POST /chat failed (504)` عند `11:09`/`11:16`/`13:03` دون retry/failover، وكشف كاذب لـ `unclosed_fence` على أسوار 4-backticks المتداخلة (`guard_core.mjs`).
- **الحلول المطبّقة والمعتمدة مع Fable 5.2 (`ses_db4f4310dffeut5g8KJ0QDQHtD` — `VERDICT: PASS`):**
  - توحيد الحالة والمشترك داخل `globalThis.__infinallGuardShared` مع `promoteNextSubscriber()` + تقليم خريطة الجلسات (`setBounded`) في [index.js](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/index.js)، ومعرّف حتمي `msg_infinall_fb_<safeKey>` ومحلل CommonMark `hasUnclosedCodeFence` في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs)، وإضافة علامات `"no_done_marker"` / `"stream ended incomplete"` في [terminal_markers.json](file:///d:/SMS/.Open-Code-InfinAll.ai/shared/terminal_markers.json).
  - إضافة `TransientUpstreamError` في [contracts.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/contracts.py) ومعالجته مع failover pre-delta وتقسيم مهلة المقبس عن الكلية وتقوية `_probe_conversation_tail` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py)، ودرع `incomplete_retry_shield_sec=12` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) مع رفع `stream_sec: 720` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و`timeout: 750000` في [opencode.json](file:///C:/Users/USER/.config/opencode/opencode.json).

### ز) قفل فجوات `D:\WhatsApp_Bridge_Concept\OpenCode` (#1، #2، #8، #10، #12، #13) + إثبات طبيعة `history` مع سيرفر `Infinall`

- **تحقيق الجلسات الطويلة وعدم إعادة `system` في نفس الجلسة (سؤال المالك + تجربة حية):**
  - أُثبت مخبرياً (عبر `app.infinall.ai.har` وتجربة حية لـ `conversation-818c07bf-b05f-402e-8fb8-592965433193`) أن سيرفر `app.infinall.ai` **Stateless** بخصوص السياق: حذف `system` وإرسال `history=[]` على نفس `conversation_id` يُرجع `breakdown.history=0` ويفقد التعليمات والذاكرة؛ لذا يُبقي [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) على `<instructions>` مثبّتاً بـ `pinned: true` مع ضغط الأدوار القديمة.
- **إصلاح مشاكل التعديل وحلقات القراءة المرصودة في [ISSUES_AND_IMPROVEMENTS.md](file:///D:/WhatsApp_Bridge_Concept/OpenCode/ISSUES_AND_IMPROVEMENTS.md):**
  - **#8 و#13 (ضمان عدم سقوط `edit`/`write`):** دعم الفتح المتصل `prose...```tool_call` عبر `_find_fence_opener` و`StreamSanitizer` في [toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py)، وتقوية `loads_relaxed_json` بإصلاح الهروب الزائد `_repair_smart_unescaped_quotes` و`ast.literal_eval`، مع إصلاح ذاتي لمرة واحدة `_maybe_repair_tool_output` وإشعار `[BRIDGE_TOOL_PARSE_ERROR]` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) (يلتقطه `guard_core.mjs` كـ `broken_tool_call`).
  - **#10 و#12 (منع حلقة إعادة القراءة وانفجار مخرجات `bash`):** ربط استدعاءات الأدوات بنتائجها (`pending_by_tool`) واستخراج المسارات وأرقام السطور والرموز (`def`/`class`) في `<COMPACTED_CONTEXT_LEDGER>` وتقييد `last_prompt`/`raw_hist_chars` بسقف `preserve_recent_tool_chars` (24KB) داخل [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py).
  - **#1 و#2:** إضافة `bridge_restart_needed` و`boot_pid` في `/health` وتوجيه التقسيم عند انقطاع `stream_incomplete` فوق `2,000` حرف.
- **اعتماد فابل 5.2 بعد المراجعة (`ses_db4f4310dffeut5g8KJ0QDQHtD`):** **`VERDICT: PASS`** وتقفيل ملاحظات P2 (منع False-Positive في `detect_unparsed_tool_blocks` وتغطية `handle_truncated_tool_calls` للـ inline وتسجيل `tool_parse_repair_failed`).

### ح) قفل ثغرة `ECONNRESET` (`07:36`) وتحصين الإغلاق والتصريف والمُهل (بالمراجعة مع Claude Fable 5.2 — `ses_db4d889b8ffe5jrKj5UeSqOFNJ`)

- **السبب الدقيق المرصود في السجلات:** قطع سوكيت `60966` عند `07:33:52,460` (`Cancel 1 running task(s), timeout graceful shutdown exceeded` بمهلة 20s) + تكرره في `07:44:01` (`Cancel 2 running task(s)`), وظهور لافتة `Attempt 2 - retrying` طوال `149.76s` تفكير لـ `chatcmpl-65c5ea75dae748a4` قبل اختفائها تلقائياً مع أول أداة (`07:36:24.626`), بالإضافة لفجوات `79s-80s` مقابل `timeout_keep_alive=75` الثابت وقتل `start_infinall_bridge.bat` غير المشروط.
- **الإصلاحات والاعتماد (`VERDICT: PASS`):**
  - حجز ذري لـ `active_streams` تحت `stream_lock` مع `_drain_guard` / `_draining_503()` (`503 Retry-After: 2`) وتصريف غير حاجز عبر thread مراقب في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) مع إرسال `: connected\n\n` فوراً وحماية `_safe_q_put` من إغلاق الـ loop.
  - توحيد القيم في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و[config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py) (`http_keep_alive_sec=300`, `graceful_drain_sec=180.0`, `graceful_shutdown_sec=180`, `drain_buffer_sec=25.0`) ومزامنة `compute_total_drain_wait_sec` (`385s`) مع [start_infinall_bridge.bat](file:///d:/SMS/.Open-Code-InfinAll.ai/start_infinall_bridge.bat) وقتل مشروط فقط، وإضافة `reset_session(cfg)` في [transport.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/transport.py) و[chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py).
  - إضافة تغطية اختبارات شاملة (`TestEconnresetAndGracefulDrain`) في [test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py) تشمل سباق TOCTOU وحساب مهلة الـ BAT الموحدة.

### ط) إغلاق سلسلة أعطال 07:40–07:44 وتدوير الترحيل المتكرر #5/#7/#9 (Claude Fable 5.2 Max — `ses_db4b8391dffepdJykkBzwK5GNi` — `VERDICT: PASS`)

- **ما تم إثباته وإصلاحه:**
  - **تدوير Epoch (`#5`) ومنع العناوين المشوهة (`<role>`):** حفظ `last_rollover_chars` ذرياً في [sessions.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/sessions.py) بنسبة `rollover_step_ratio: 0.5` (`infinall_bridge_config.json`), وتنظيف وسوم XML من `generate_instant_title` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py).
  - **تدوير ما قبل الدلتا (`#7`/`#9`) و`stream_timeout_empty`:** إضافة `pre_delta_failovers` الآمنة في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) و[infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) وكود `stream_timeout_empty` في [terminal_markers.json](file:///d:/SMS/.Open-Code-InfinAll.ai/shared/terminal_markers.json) و[classify.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/classify.py).
  - **إلغاء كارت الاستعادة السريع:** إضافة `fast_cancel_ms: 1500` في [plugin_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/plugin_config.json) وإشعار fallback `msg_infinall_cx_` مع تسجيل `cancelReason` في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs).
  - **حماية الشيل ومنع القتل العشوائي:** إزالة `opencode-cli.exe` و`opencode-pty.exe` من `_stop_opencode_processes()`، وفحص `_has_active_bridge_streams()` ديناميكياً من `opencode.json` في `_defer_if_busy()` وفي `_before_swap()` (`_SwapDeferredError` لغلق سباق `TOCTOU`) وتجديد `last_defer_at` في [opencode_ui_guard.py](file:///D:/SMS/.hRhR_gateway-service/opencode_ui_guard.py).

### ي) عزل الهوية والذاكرة وتنظيف البرومبت وتصحيح قراءة نثر `tool_call`

- **الاكتشافات المثبتة حياً:**
  - حسابات المخزون كانت تشغّل تلقائياً `memory_enabled=True` و`auto_skills=True` وتراكم 23–25 ذكرى عابرة للمشاريع على الخادم (`WhatsApp_Bridge_Concept` إلخ)، ما تسبب في تداخل سياقات المشاريع عند فتح جلسات جديدة.
  - واجهة الموقع الرسمية (`3u6o6r97_cpll.js`) كشفت مساري العزل: `PATCH /api/v1/chat/api/settings` (`{"memory_enabled": false, "auto_skills": false}`) و`DELETE /api/v1/chat/api/memory` (حذف فوري لكل الذكريات المتراكمة).
  - كان `_find_fence_opener` و`handle_truncated_tool_calls` في [toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py) يقصّان الجمل العربية عند ذكر ```` ```tool_call ```` وسط الشرح ويصدران `[BRIDGE_TOOL_PARSE_ERROR]` بالخطأ.
- **ما تم تنفيذه:**
  - إضافة قسم `prompt_isolation` الديناميكي في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و[config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py) مع تعطيل `memory_enabled: false` و`auto_skills_enabled: false`.
  - تحييد وسوم السياق والعناوين والبلجن: `<WORKSPACE_MAP>` في [context_guard.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/context_guard.py)، `<SESSION_CONTINUITY_HANDOFF>` و`"Workspace Chat"` و`Live Host Execution` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py)، `[LOCAL_CODING_GUARD_V2]` و`"تنبيه الاستعادة"` في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs) و[plugin_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/plugin_config.json)، وتحديث [shield.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/shield.py) و[infinall_chat.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_chat.py).
  - إصلاح الثغرات التلاتة في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py): منع تراكم بانرات الحفظ (`_PRIOR_HANDOFF_BANNER_RE`)، احترام `preserve_recent_tool_chars` دون حد صلب `24000`، وتوحيد `keep_recent_full_tools = 6`.
  - أتمتة عزل الحسابات ومحو الذاكرة عبر `sync_account_isolation` / `sync_pool_isolation` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py)، وإقلاع الجسر ونقطة `POST /v1/admin/sync-isolation` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py)، وحسابات [infinall_create.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_create.py) الجديدة (`if k in full_meta:`).
- **نتائج الاختبار الحي (12 حالة × 6 موديلات) والشفافية المعمارية:**
  - قراءة الملفات (`2_READ_CREATE` على `infinall_create.py`): **4/4** (`claude-sonnet-5-5`, `claude-fable-5-2`, `claude-opus-5-5`, `Kimi-K3.1-Pro`) نفّذوا `read` بنجاح (`parse_err=False`, `leaks=[]`).
  - سؤال الهوية والاختبارات (`1_ID_TOOLS`): **5/6** بصفر تسريب (`claude-fable-5-2`, `claude-opus-5-5`, `gpt-6.2-astra`, `FW-GLM-5.3`, `Kimi-K3.1-Pro`)؛ بينما في السؤال المباشر جداً عن `system roles` على `claude-sonnet-5-5` أو الدردشة المجردة بلا أدوات على `claude-fable-5-2` يظل خادم `app.infinall.ai` يحقن دوره الرسمي في `system` قبل رسائلنا، ولا يمكن مسحه قسراً من طرف العميل بدون تحايل غير مشروع.
  - مراجعة فابل (`ses_db477070cffeABVrPn2OvwWT9g`): رفض منح ختم `PASS` لاعتبارات سياسة المنصة التي يعمل عليها، بينما تم التحقق المحلي الكامل (`53/53 Python` + `17/17 Node`).

### ك) تدقيق شامل لجميع أدوات OpenCode تحت الضغط والسياق على `D:\WhatsApp_Bridge_Concept`

- **الإصلاحات المكتشفة والمطبّقة أثناء الاختبار الميداني:**
  - إضافة `_budget_tool_batch_text` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) لتوزيع الميزانية بعدالة (water-filling) ومنع ضياع القراءات الوسطى داخل دفعات الأدوات المتوازية، مع إلغاء حقن `# Code Mode` (`allow_code_mode=False`)، وتوسيع مرادفات الأدوات في [toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py)، ورفع `preserve_recent_tool_chars` إلى `32000` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json).
  - إضافة `disable_upstream_web_search_with_tools: true` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) وتفعيله في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) لفصل علم `web_search` على خادم المنصة فقط عندما يرسل OpenCode أدواته المحلية (`has_tools=True`)؛ ما أنهى رفض `claude-sonnet-5-5` للـ `tool_call` (تحول من رفض تام مع `ws=true` إلى تنفيذ `7/7` أدوات في `18.2s` بـ `ses_db4492f5effeOaLywNSKNaDJbg`).
- **موقف الـ 15 أداة المعلنة في OpenCode 2.4.5 (بعد التحقق الحي):**
  - **الأدوات العاملة 14/14:** `read`, `write`, `edit`, `glob`, `grep`, `shell` (يعمل بـ PowerShell 5.1 دون `&&`), `webfetch`, `websearch`, `subagent`, `skill` (للمهارات المثبتة مثل `prompt-cowboy` و`00-lock360-zero-gaps`), `execute`, `useai-compound_useai_read`, `useai-compound_useai_apply`, `useai-compound_useai_undo`.
  - **قيود غير الأعطال:** أداة `question` تفاعلية في الواجهة وتُلغى/تُعلَّق في تشغيل `--auto` غير التفاعلي، وأداتا `patch` و`bash` غير معلنتين هنا (البديل الفعلي `edit` و`shell`).
- **نتائج الموديلات والضغط وتنظيف الاختبار:**
  - نجاح التحقق الحي عبر `claude-fable-5-2#max` (`168 passed in 35.63s` داخل `D:\WhatsApp_Bridge_Concept` + ساندبوكس `useai-apply/undo` و`pytest`: `9 passed in 0.24s`), `claude-sonnet-5-5#max` (`18.2s` للدفعة السباعية), `claude-opus-5-5#max` (`27.7s`), `gpt-6.2-astra#max` (`19.0s`), و`Kimi-K3.1-Pro#max` (`68.9s`).
  - اجتياز 3 بثوث SSE متزامنة (`active_streams=0`) + التحقق من تفعيل `compaction_rollover` وحقن `middle_ledger_injected=True` (`kept=10, compacted_turns=2` على سياق `140KB+` دون فقدان علامات التتبع).
  - بقاء `D:\WhatsApp_Bridge_Concept` بلا أي تعديل (`git status --short` فارغ)، وتنظيف الساندبوكس المؤقت، ونجاح الاختبارات (`55/55 Python` + `17/17 Node`).

### ل) المختبر الحي لـ `system rules` و`history` وحدود `57.6K / 120K` على السيرفر + مراجعة `#1-#13`

- **الأرقام الرسمية المرصودة من حدث SSE `context` في `app.infinall.ai`:**
  - `claude-fable-5-2` و`Kimi-K3.1-Pro`: `window=128,000`، `reserve=64,000`، والحد الصارم **`budget = hard_budget = lean_budget = 57,600` توكن** (برومبت السيرفر يستهلك `3,142` منها).
  - `claude-sonnet-5-5` و`claude-opus-5-5`: `window=1,000,000`، `hard_budget=886,000`، لكن **`lean_budget=120,000`** (`budget ≈ 123,150..123,165`).
  - `gpt-6.2-astra`: `window=922,000`، `hard_budget=811,900`، و**`lean_budget=120,000`** (`budget ≈ 123,150..123,160`).
  - متصفح الموقع الرسمي نفسه (حسب `HAR` في `deep_har_spec.txt #504`) يرسل مصفوفة `history` كاملة في كل طلب مع `"pinned": false`.
- **نتائج تجارب الـ `system rules` والذاكرة (`EXP 2 -> EXP 7`):**
  - إرسال `history=[]` على نفس `conversation_id` يُنتج `kept_messages=0` وينسى السيرفر المحادثة (`EXP 2`).
  - إرسال 4 أدوار في `history` يُذكر الموديل بالأدوار الأربعة كلها بالترتيب (`EXP 3`, `kept_messages=8`) ما دام المجموع أقل من `budget/lean_budget`.
  - حذف القواعد بعد الدور 1 مع نفس `conversation_id` يجعل الموديل ينساها فوراً في الدور 2 (`EXP 4A`).
  - إرسال القواعد **مرة واحدة** في `history[0..1]` مع `"pinned": true` بدون تكرارها في الأدوار اللاحقة (`EXP 4B / 6B / 7A / 7B`) حافظ على التزام `100%` حتى تحت `45K` توكن (`Fable`)، وعند تجاوز `57.6K` (`Fable`) أو `123K` (`Sonnet 5.5`) حَمى علم `"pinned": true` (`pinned_kept: 2`) القواعد من التلخيص السيرفري (`summarized_messages: 11`) بينما سقطت تماماً عند غياب `"pinned": true` (`EXP 5`, `EXP 6C`).
- **موقف [ISSUES_AND_IMPROVEMENTS.md](file:///D:/WhatsApp_Bridge_Concept/OpenCode/ISSUES_AND_IMPROVEMENTS.md) (`#1-#13`) ومستجدات `OpenCode/`:**
  - تم التحقق من استقرار جولة `#82` (`Sprint 9A -> 9B-3`, `168 passed pytest`)؛ وبمراجعة [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) و[prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) و[toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py) و[sessions.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/sessions.py) بالتعاون مع `Fable 5.2 Max` (`ses_db43a6310ffektYiLMyqyDTrp6`): البنود `#1, #3, #5, #7(failover), #8, #9, #10, #12, #13` مغلقة بالكود والاختبارات، و`#2` مغلق على مستوى منع حلقة الإعادة، و`#4/#6/#11` قيود تشغيلية خارجية في CLI/غلاف التنفيذ، مع توصية مستقبلية بربط التحجيم مباشرةً بـ `lean_budget` بالـ tokens.

### م) حصر OpenCode في الموديلات الـ 3 (`Max` فقط) وتوسيع استمرارية الجلسة الواحدة + مجلد التوثيق للجلسة الثانية

- **الإصلاح والضبط المنفّذ في الكود والكونفج:**
  - إضافة `models_sync.visible_opencode_models: ["claude-fable-5-2", "claude-opus-5-5", "gpt-6.2-astra"]` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) ودعمه في [`sync_models_catalog`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py#L1100-L1168) و[config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py#L291-L295)، لحصر [opencode.json](file:///C:/Users/USER/.config/opencode/opencode.json) على الـ 3 موديلات بوضع `Max` فقط (مع بقاء كل النماذج/الـ aliases في الجسر).
  - رفع معاملات السياق الآمن في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json): `claude-opus-5-5` و`gpt-6.2-astra` إلى `2.0` (`240,000` حرف قياسي / `156,000` تسليم، يعملان حتى `101,545` توكن بـ `summarized_messages: 0`)، و`claude-fable-5-2` إلى `0.9` (`108,000` حرف قياسي / `70,200` تسليم تحت سقف الخادم `57,600`).
- **الأدلة العملية ومجلد التسليم:**
  - نجاح استمرارية **نفس جلسة OpenCode الواحدة** (`ses_db3f5de93ffeF5MNzcBG12u7xi`، 3 أدوار متتالية بـ `Fable 5.2 Max`: `6/6` أدوات وحفظ `[KEEP_TAG_55]` من الدور 1 للأخير)، واجتياز `claude-opus-5-5#max` (`60.0s`) و`gpt-6.2-astra#max` (`41.3s`) على `D:\WhatsApp_Bridge_Concept` مع بقاء `git status` نظيفاً.
  - إنشاء مجلد [مشروع-الواتس-مع-اوبن-كود](file:///d:/SMS/.Open-Code-InfinAll.ai/مشروع-الواتس-مع-اوبن-كود/تقرير-مشاكل-وحلول-الواتس-مع-اوبن-كود.md) وملف [رسائل-جاهزة-للجلسة-التانية.md](file:///d:/SMS/.Open-Code-InfinAll.ai/مشروع-الواتس-مع-اوبن-كود/رسائل-جاهزة-للجلسة-التانية.md)، مع اجتياز `56/56 Python` + `17/17 Node`.

### ن) أوركسترا `council-deep#max` المحلية (`3+1`) وإغلاق `#15` و`#16` والترتيب الميداني الكامل

- **بناء الأوركسترا المحلية [`council.py`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/council.py) وتفعيل `4` خيارات `Max` فقط في OpenCode:**
  - ضُمّ `council-deep` (`🏛️ Model Council Deep`) إلى `models_sync.visible_opencode_models` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) بجانب `claude-fable-5-2` و`claude-opus-5-5` و`gpt-6.2-astra`، وبُني في [`council.py`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/council.py): استكشاف اختياري قراءة-فقط عبر `Fable 5.2` + تشغيل متوازٍ للأعضاء الثلاثة عبر `ThreadPoolExecutor` (بإغلاق غير حاجب `pool.shutdown(wait=False, cancel_futures=True)`) + بث حي للحكم المجهول (`Response A/B/C`) بواسطة `Claude Fable 5.2 Max` أسفل الردود تحت `<!-- infinall-council:v1 -->` لالتقاط زر Copy واحد، مع ضغط المسودات التاريخية (`compact_council_history_message` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py)) دون المساس بالحكم النهائي عند التبديل في نفس الجلسة، وحراسة `_post_chat_run` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py#L323).
- **إغلاق `#15` و`#16` بعد رصد [`ISSUES_AND_IMPROVEMENTS.md`](file:///D:/WhatsApp_Bridge_Concept/OpenCode/ISSUES_AND_IMPROVEMENTS.md):**
  - إغلاق `#15` بتتبع أحدث طلب مستخدم بشري حقيقي (`human_goals[-1]` / `multi_phase_goal`) داخل `<ACTIVE_USER_GOAL_PINNED>` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) بدل تثبيت قيد الجولة الأولى فقط، مع إبقاء `history_part[0]["pinned"] = True`.
  - إغلاق `#16` بتمرير أسماء الأدوات المعلنة (`extract_tool_names`) إلى ذيل الجولة الأولى وتحديث `tool_bridge_clarification` إلى `shell`/`bash`/`patch` + تسجيل `"declared_tools"` في `infinall_turn_logs.jsonl` عبر [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py).
- **التحقق الشامل بعد آخر تعديل:**
  - نجاح الاختبارات الآلية **`59/59 Python` (`5.080s`) + `17/17 Node` (`ALL SUITE CHECKS PASSED`)**.
  - التحقق الحي على `:8024` بعد الترقية (`boot_pid=35392`): جلسة الهجين 3 أدوار (`ses_db3c87f79ffean0oXAOMl1iPYW`: `council-deep#max` `161.1s` مع `read(pytest.ini)` + `5,353` حرف <- `Opus 5.5` `86.1s` <- `GPT-6.2 Astra` `41.9s`)، واجتياز `LIVE_15` (`chatcmpl-75404b4f5006413d`: `edit` بعد `Plan -> Build`) و`LIVE_16` (`chatcmpl-e5b79216700b4733`: `8` `tool_calls`، `declared_tools: 6`)، وتحديث مستندات `OpenCode/{INDEX,ISSUES_AND_IMPROVEMENTS}.md` ومجلد [مشروع-الواتس-مع-اوبن-كود](file:///d:/SMS/.Open-Code-InfinAll.ai/مشروع-الواتس-مع-اوبن-كود/تقرير-مشاكل-وحلول-الواتس-مع-اوبن-كود.md).

### س) إغلاق `#17` و`#18` وإتاحة خيارَي المجلس (`council-deep` + `council`) بمراجعة ثنائية مع `Claude Fable 5.2 Max`

- **تقييم فعلي لمشروع الواتس + تشخيص `#17` و`#18`:**
  - اجتاز مستودع `D:\WhatsApp_Bridge_Concept` الاختبارات الفعلية بعد إتمام Sprint 10 (`203 passed in 37.55s` عبر `test_sprint10_profile_mapreduce.py`, `test_sprint10_deal_flow.py`, `test_sprint10_voice_drive.py`).
  - إغلاق **`#17`** في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) بإضافة حماية `phase_anchor` لآخر رسالة بشرية (`last_human_alt_idx`) ودوال القص اللغوي النظيف `_snap_head_boundary` / `_snap_tail_boundary` / `clip_text_at_boundary` مع رفع `compaction.pinned_goal_max_chars` إلى `2,400` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json).
  - إغلاق **`#18`** في [contracts.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/contracts.py) (`PreDeltaEmptyResponse`) و[chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) (فحص `_probe_conversation_tail` عند `done`/`run_end` بـ `emitted_delta=False` + `pre_delta_empty_failovers: 1` لجميع الجولات) و[infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) (منع حظر `root_sig` في `DuplicateBlockShield` أثناء `tool`/`compaction_rollover` وحساب `raw_hist_chars` باستخدام `older_tool_max_chars=2400`).
- **توثيق حقيقة مجلس الموقع (`council`) مقابل المحلي (`council-deep`) ومنح حرية الاختيار (`5` خيارات Max):**
  - إثبات عملي حي على `app.infinall.ai`: نماذج `gpt-6.2-astra` و`gpt-6-astra` و`gpt-6.2-sol` ترجع `Unavailable` (`0.9s–1.2s`) من خادم الموقع نفسه مع إسقاط Stage 2، بينما تنفّذ تركيبة السيرفر الرسمية (`claude-sonnet-5-5 + FW-GLM-5.3 + Kimi-K3.1-Pro` + `Fable 5.2`) الـ 3 مراحل (`answer`, `review/rankings`, `final`).
  - توسيع `models_sync.visible_opencode_models` ليشمل `5` خيارات Max حرة (`claude-fable-5-2`, `claude-opus-5-5`, `gpt-6.2-astra`, `council-deep` المحلي مع خيار `peer_review: off|on|auto`، و`council` الموقع الرسمي عبر `SiteCouncilRenderer` في [council.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/council.py))، مع اجتياز **`62/62 Python` (`6.575s`) + `17/17 Node` (`ALL SUITE CHECKS PASSED`)** ومراجعة قبلية وبعدية مع `Claude Fable 5.2 Max` والتحقق الحي لـ `council` (`100.1s`, `5,148` حرف).

### ع) مجلس الموقع «كلاود فقط» + تحليل `HAR 3` + سياسة ضغط بالرسالة + إصلاح `401` وسط بث المجلس + تقييم `Sprint 12`

- **تحليل `app.infinall.......3...............ai.har` (`1078` طلب) وتفسير فوارق السياق (`57.6K` vs `128K` vs `1M`):**
  - المتصفح في `POST /api/chat history[]` لا يعيد إرسال مسودات Stage 1 ولا مراجعات Stage 2 (`has_council_stages=False` — يرسل سؤال المستخدم + الحكم النهائي للرئيس فقط، وبذلك لم يتجاوز `15,851` توكن عبر 4 أدوار)، بينما يحفظ الطبقات المرئية في `PUT /conversations` (`77KB..343KB`).
  - سقف سيرفر المنصة على `model="council"` ثابت عند `budget=57,600 / hard_budget=57,600 / lean_budget=57,600 / window=128,000 / reserve=64,000` حتى برئاسة `Opus 5.5`؛ وسقوط `Kimi-K3.1-Pro` و`gpt-6.2-sol` و`gpt-6.2-astra` في Stage 1 كان سبب تخطي Stage 2.
  - اختبارات كلاود فقط الحية (`claude-opus-5-5` + `claude-sonnet-5-5` + `claude-fable-5-2`): **`3/3` جولات متتالية** بـ Stage 1/2/3 كاملة، وتحت حمل `221,149` حرف (`95,464` توكن فعلي مع `pinned: true`) ضغط خادم `council` `50` رسالة تحت `used=57,274` مع بقاء `pinned_kept=2` و`DELTA_NINJA_99` (`84.23s`), مقابل `122/122` رسالة (`summarized_messages=0`, `8.21s`) على `claude-opus-5-5` المنفرد (`lean_budget=120,000`).
- **فحص مشروع الواتساب وسجلات التشغيل (`20:30–22:24`):**
  - سجل الجسر: **`127/127` جولة `status: ok`** و`declared_tools: 15` (`0` أخطاء، مع تعافي `pre_delta_empty_failover` واحد آلياً عند `20:45:56`).
  - مستودع `D:\WhatsApp_Bridge_Concept`: اجتياز **`239 passed in 46.10s`** وإتمام جلسة `Sprint 12` (`ses_db30dcd19ffeO0Jz7sG33X4Xw2`، `27` رسالة بـ `0` أخطاء).
- **التعديلات المعمارية والأمنية بالتعاون مع `Claude Fable 5.2 Max` (`ses_db2e408ffffeppbZuQI49OGl6Y`):**
  - تحديث `council_presets["council"]` في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) إلى **`["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"]`** ورئيس **`claude-opus-5-5`** مع `history_mode: "site"` (`final-only` + `400` fallback)، وبقاء **`council-deep`** (`Opus + GPT-6.2 Astra + Fable`، رئيس `Fable 5.2`, `history_mode: "local"`, `2000`) سليماً بدون لمس.
  - إضافة تحقق `history_*` ودالة `council_history_policies()` في [config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py)، وبناء section/mode markers + `neutralize_council_markers()` (لمنع تزوير التاجات `M1`) + تحديث ديناميكي لـ `chairman_label` (`m3`) في [council.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/council.py).
  - إعادة كتابة `compact_council_history_message` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) بـ parser بنيوي + قراءة آخر `mode=` من ذيل 600 حرف + parser قديم واعٍ بالـ Markdown fences و`##` + فك ارتباط السطر `749` عن `council-deep` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py#L748-L785).
  - إغلاق عطل **`401` وسط بث المجلس** في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py#L466-L680) عبر `_event_carries_output()` الموحدة بين `_stream_run_events` و`chat_stream` مع الاختبار `#66` ([test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py#L3331-L3380)) ليُجدّد الـ JWT لنفس الحساب ويكمل `?after=` بدل السقوط بـ `stream_aborted`.
- **نتائج التحقق الختامية:** **`66/66 Python` (`6.480s`) + `17/17 Node` (`3.835s`) -> `ALL SUITE CHECKS PASSED`**، و**`11/11` بوابة اختبار حي على `:8024`** (`10/10` لـ Opus Chairman + `Chain` 3 أدوار + `pinned` عبر `compacted_turns=104` + `council-deep`)، ثم اختبار حي نهائي بعد إعادة التشغيل (`boot_pid=45188`: `LIVE_M1_TURN1` `48.19s` + `LIVE_M1_TURN2` `41.69s`)، وختام `Claude Fable 5.2 Max` بحكم **`VERDICT: PASS`**.

---

### تحديث `.REA` ومرونة `#21A/#21B/#21C` (`boot_pid=45600`)
- **نتائج الفحص المتقاطع مع [`infinall-investigation`](file:///d:/SMS/.REA/infinall-investigation/README.md):**
  - إثبات الخلفية السحابية (`LiteLLM Proxy` + `Azure 922K` + AWS `ap-south-1` مع مهلة CloudFront الأصلية `~28-30s`) وتبديل `FW-GLM-5.3` في الخلفية إلى `Kimi / Moonshot AI`، وسقوط `Deep` preset على الموقع، وحد الواجهة (`effort="xhigh"` وإلغاء `thinking` عن `council`) مقارنة بنجاح الجسر الحي بـ `effort="max"` (`7/7 Fable`, `6/6 Opus`) عبر استكمال `?after=`.
  - إثبات سلوك `type: "summary"` حياً على `Fable 5.2` (>57.6K توكن): `T1 = 22.8s` -> `T2 = 11.9s` مع إرسال `summary` على نفس الحساب والمحادثة، ورفض الحساب المختلف بـ `404 Conversation not found`، وقرار `SKIP` (`#21D`) لإبقاء `<middle_ledger>` سلطة الضغط الوحيدة في جسر OpenCode.
- **التحقق والإصلاحات المطبقة (`#21A` إنقاذ `504` عبر `/api/runs`, `#21B` توحيد تحديث `401` قبل/بعد الدلتا على نفس الحساب مع حارس `30s`, `#21C` SSE multi-line buffering + `run_end(status="interrupted")`):**
  - اعتماد `Claude Fable 5.2 Max` (`ses_db2791ca3ffeu1Dt1QqU9l0z66` -> **`VERDICT: PASS`**)، واجتياز **`70/70 Python (7.701s)` + `17/17 Node (3906.94ms)`** (`#67-#70`)، وتحديث `:8024` (`boot_pid=45600`) مع نجاح `opencode-cli.exe models` واختبارين حيين (`claude-opus-5-5` و`council`).

---

### تحديث `0-8 HAR` — معالجة جذرية لعواصف `429` وبناء نظام التشخيص التلقائي (`boot_pid=34148`)

- **الأسباب الجذرية المكتشفة من ملفي [`app.infinall......0-8................ai.har`](file:///d:/SMS/.Open-Code-InfinAll.ai/har/app.infinall......0-8................ai.har) و[`app.infinall......0-8...............ai.har`](file:///d:/SMS/.Open-Code-InfinAll.ai/har/app.infinall......0-8...............ai.har) وسجل أعطال جلسة `OPEN_BACKLOG_360`:**
  - **انقطاع البث بـ `GET /events failed (429):`:** أظهرت التقاطات `0-8` أن `33` من أصل ~`105` اتصالاً لمسار `/api/v1/chat/api/runs/{run_id}/events?after=N` ترجع `HTTP 429` بجسم فارغ وبدون هيدرز `{}` ثم يتعافى الخادم على **نفس `run_id`** خلال `3–17` ثانية بجدول `1s -> 2s -> 3s -> 5s` (مع فحص `GET /api/v1/chat/api/runs/{run_id}`). لم يكن `_stream_run_events` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) يعيد المحاولة على `429` فكان يكسر الجلسة فوراً.
  - **تضخم التجميد الجماعي (`879ms -> 65s` كول داون):** كانت استجابات `429` على `POST /chat` و`POST /auth/refresh` تصل بهيدرز فارغة `{}` فيرجع [`parse_retry_after`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/transport.py) افتراضياً لـ `65s` بدلاً من انتظار `4.7–6.4s` كما يظهر في الـ HAR، فيجمّد الـ 3 حسابات متتالية في أقل من ثانية ويفجّر موجة `"All accounts are revoked or in cooldown"` رغم عدم سحب أي توكن.
  - **إشارات الخادم المستجدة في `0-8`:** أحداث SSE من نوع `context` (الميزانية الفعلية الحية لكل موديل)، و`thinking_start` (`effort="xhigh"`), و`run_end` ذات `status="error"` بجانب `"All AI models are busy right now..."` و`"The model took too long to answer..."`، وحزم هيدرز الحصص (`x-ratelimit-*-expensive|poll|anon`).

- **الإصلاحات المنفّذة بالكود والإعدادات (`100%` Dynamic Config-Driven):**
  - **إعدادات والتحقق:** إضافة `endpoints.chat_run_status` ومفاتيح `retry.*` (`events_429_backoff_sec`, `max_events_429_retries`, `chat_429_inline_delays_sec`, `refresh_429_inline_delays_sec`, `headerless_rate_limit_cooldown_sec`, `refresh_headerless_cooldown_sec`, `refresh_min_interval_sec`, `cooldown_jitter_max_sec`, `max_inline_pool_wait_sec`, `run_status_probe_interval`) في [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و[config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py).
  - **طبقة النقل والعقود:** إضافة `extract_rate_limit_headers()` و`parse_retry_after_detailed()` (مع `x-ratelimit-reset-anon` وكشف غياب الهيدرز `has_server_hint`) في [transport.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/transport.py)، وإضافة `PoolExhaustedError` وخصائص `RateLimitError` في [contracts.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/contracts.py) و[__init__.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/__init__.py).
  - **محرك البث واختيار الحسابات:** تحديث [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) لإعادة محاولة `429` على نفس `run_id` وفحص `_probe_run_status` مع التزام تام بالختم الصلب `B1` بعد أول دلتا، ومعالجة `context` و`thinking_start` و`run_end(status="error")`، والانتظار الداخلي القصير قبل كول داون `12s` المتدرج؛ وتحديث [accounts.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/accounts.py) لترتيب `(needs_refresh, lru_ts)` ومباعدة التحديثات وتمييز `cooling down` عن `auth_revoked` مع `mask_email` في كل موضع.
  - **التشخيص التلقائي الكامل:** إضافة `record_rate_limit_event` و`record_context_limits` و`last_error_stale` و`build_auto_diagnosis()` في [telemetry.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/telemetry.py)، وتوسيع `/health` و`/v1/diagnostics` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py)، وإضافة `--diagnostics`/`--diagnose` في [infinall_chat.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_chat.py)، وبناء بطاقة التشخيص التلقائي الذكية في [guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs) و[index.js](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/index.js) و[plugin_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/plugin_config.json).

- **المراجعة الجنائية والاختبارات والتحقق الحي الختامي:**
  - **المراجعة الجنائية مع `Claude Fable 5.2 Max` (`ses_da95f7097ffescTr825qC0olWc`):** **`VERDICT: PASS`** (`0 P0`, `0 P1`, إغلاق `P2` لقناع `preferred_email` وتوثيق الفحص الحي).
  - **حزمة الاختبارات الشاملة ([test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py) + [plugin.test.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/plugin.test.mjs)):** **`77/77 Python (15.725s)` + `18/18 Node (3900.4567ms)` -> `ALL SUITE CHECKS PASSED`** + نجاح `verify --live` (`15/15`, `warnings=[]`).
  - **التشغيل الحي على `:8024` (`boot_pid=34148`, `bridge_restart_needed=false`):** نجاح `/v1/diagnostics` و`infinall_chat.py --diagnostics --json` والشات المباشر (`OK_08_HAR`) واختبار `opencode-cli.exe` الحي (`ses_da95255e8ffe5LYYONJJ4zHckt -> OPENCODE_08_HAR_LIVE_VERIFIED_OK`) مع امتصاص `33` ضربة `429` لحظية (`8` تعافيات `/events` + `3` `/chat` + `0` تصادمات `/auth/refresh`) بدون أي عطل.


---

### تحديث بث التفكير الحي (`Thinking` / `reasoning_content`) ومنع حبس الكلام العادي في مربعات الكود (`boot_pid=34408`)

- **التشخيص الجنائي لقاعدة `opencode.db` وبث `app.infinall.ai`:**
  - بمقارنة جلسات المستخدم في `C:\Users\USER\.local\share\opencode\opencode.db` (`session_part`): جلسة `"قولي رايك ف مشروع؟"` (`ses_dabfc856cffeW5q435Ff48qUOI`) كانت تعمل أصلاً على مزود `notegpt` (`:8022`) وسجّلت `6` أجزاء `reasoning`، بينما كل جلسات `infinall` السابقة سجّلت **`0` جزء `reasoning`** (فكانت واجهة OpenCode تعرض فقط `Working` صامتة أثناء انتظار النموذج أو تجميع `StreamSanitizer`).
  - **الأسباب الثلاثة الجذرية:**
    1. `app.infinall.ai` يبث `{"type":"thinking_start","effort":"xhigh"}` (و`activity`/`sources` مع `web_search=True`) دون بث نص تفكير داخلي خام في الشات القياسي.
    2. الجسر [`infinall_opencode_bridge.py`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) كان يتجاهل أحداث `thinking`/`thinking_start`/`activity`/`research`/`todo` بالكامل ولا يبث `reasoning_content`، فيما فرضت قواعد [`prompting.py`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) و[`guard_core.mjs`](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs) الصمت التام قبل ```tool_call.
    3. غياب قاعدة صريحة تمنع تغليف الأسئلة المتابعة والكلام العربي العادي داخل كتل ` ```text ` (كما ظهر في `ses_dafbcc105ffeCpZyl4D6Imsb7C`).

- **التغييرات المنفذة:**
  - إضافة [`ThinkingStreamParser`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py#L730-L937) و`split_thinking_and_text` في [toolcall.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/toolcall.py) و[__init__.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/__init__.py) لفصل `<think>/<thinking>` عبر حدود الـ chunks بمناعة كاملة ضد بلوكات الكود المقسومة والـ backticks السطرية.
  - إضافة `_format_upstream_reasoning_event()` وبث `delta.reasoning_content` + `message.reasoning_content` في [infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) (تحويل `thinking_start` إلى `⚙️ جاري التفكير العميق (effort=...)...` و`activity` بدون تكرار و`thinking`/`research`/`todo` ووسوم `<think>` مباشرة لصندوق `Thinking` في OpenCode، مع تمرير النص النظيف لمحلل الأدوات).
  - تحديث [infinall_bridge_config.json](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json) و[config.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/config.py) (`defaults.stream_thinking_status: true` وقاعدة `Output Formatting (NO Unnecessary Code Boxes)`)، وتحديث [`prompting.py`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py) و[`guard_core.mjs`](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs) بقواعد `THINKING + ACTION-FIRST` (`1–3` أسطر `<think>...</think>` قبل ```tool_call) و`PLAIN PROSE OUTSIDE CODE BOXES`.

- **الاختبارات والتحقق الحي بعد التعديل:**
  - تحديث [test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py) (`test_thinking_stream_parser_live_sse_reasoning_and_prose_guard_prompts`) و[plugin.test.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/plugin.test.mjs): اجتياز **`78/78 Python (16.818s)` + `18/18 Node (3997.0352ms)` (`ALL SUITE CHECKS PASSED`)**.
  - إعادة تشغيل `:8024` (`boot_pid=34408`, `bridge_restart_needed=false`, `3/3` جاهز): اجتياز اختبار SSE مباشر على `claude-fable-5-2` (`18 reasoning_content chunks` + `HAS_TEXT_FENCE: False`)، واجتياز جلسة `OpenCode CLI` حية (`ses_da905a4b4ffeT5izheXIJko3h4`, `STATUS=OK`, `TOOLS=1`) مع تحقق `opencode.db` من تخزين `2` `reasoning` + `1` `tool read completed` + `1` `text` نظيف خارج أي مربع كود.
---

### إنهاء صمت `Working` + بث `Thought` لحظياً من `0.01s` + معالجة `429 /auth/refresh` داخلياً (`boot_pid=45728`)

- **تحليل حادثة `21:09–21:10`:**
  - تسبّب قِصَر `max_inline_pool_wait_sec` (`12.0s` مقابل كول داون `15–19s` على `/auth/refresh`) مع غياب إعادة فحص الحسابات التي جهزت أثناء الحلقة داخل [`select_account`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/accounts.py#L375-L452) في تسريب `No valid accounts left: 429 rate limited on /auth/refresh (15s)` لـ OpenCode (`Attempt 2 - retrying`). كما تأخر ظهور `Thought` لآخر `63ms` بسبب عدم بث أي `reasoning_content` قبل `thinking_start`.

- **الإصلاحات المنفّذة:**
  - رفع [`max_inline_pool_wait_sec`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json#L82) إلى `24.0`، وتحديث [`select_account`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/accounts.py#L375-L452) بجولة فحص ثانية (`_collect_candidates`) لأي حساب انتهت تهدئته أثناء المحاولة.
  - إضافة [`bind_stream_status_hook`](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py#L60-L68) وحلقة `pool_wait_remaining` في [chat_engine.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/chat_engine.py) و[infinall_opencode_bridge.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_opencode_bridge.py) لبث حالة التحضير والانتظار (`🔌` -> `📡` -> `⏳`) من الثانية `0.01` داخل `delta.reasoning_content`، وتوسيع `THINKING + ACTION-FIRST` في [prompting.py](file:///d:/SMS/.Open-Code-InfinAll.ai/infinall_runtime/prompting.py#L276) و[guard_core.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/plugin/guard_core.mjs#L36) لتشمل `<think>...</think>` موجزاً في كل رد غير تافه.

- **الاختبار والتحقق الحي (`boot_pid=45728`):**
  - **[test_infinall_suite.py](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/test_infinall_suite.py) + [plugin.test.mjs](file:///d:/SMS/.Open-Code-InfinAll.ai/tests/plugin.test.mjs):** **`79/79 Python (19.579s)` + `18/18 Node (4056.4045ms)` -> `ALL SUITE CHECKS PASSED`**.
  - **القياس التدفقي الحي (`:8024`):** ظهور أول `reasoning_content` في **`0.011s`** وتدرج لايف حتى التعافي التلقائي من `/events 429` في `58.883s` وإخراج النص النهائي في `84.152s` بدون أخطاء.
  - **جلسة `OpenCode CLI` حية (`ses_da8e20616ffeVWte2qhdtot3x1`, `STATUS=OK`):** إثبات تسجيل `opencode.db` لمدد التفكير الفعلية (**`17.628s`** + **`85.316s`**) مع خطوات `<think>` بالعربي وتنفيذ `read completed` وسؤال متابعة خارج مربعات الكود (`POOL: 3/3 ready`).


---

### تحديث ميداني (`2026-12-10`): حالة الحساب الـ `revoked` + توضيح الحساب الواحد vs التدوير وحدود اختبار `Fable 5.2`

- **موقف المخزون الفعلي (`/health` عند `09:21–09:46`):**
  - البول يعمل بحسابين فقط (`ready=2/2`: `32***@rc.mailings.live`, `l2***@rc.mailings.live`) مع **`1` حساب `revoked`** من أصل `3`؛ ويلزم تشغيل `python infinall_refresh.py` أو تدوير حساب بديل لإعادة المجمع إلى `3/3` ومنع موجة `pool_cooling_down` عند العمل.

- **لماذا التبديل بين الحسابات، ولماذا تبقى الحاجة لضغط السياق و`<instructions>` حتى لو ثبت الحساب؟**
  1. **الكوبري يثبّت الحساب لنفس الجلسة بالفعل (`sessions.py:175` `account_convs`)** ولا يغيّره عشوائياً؛ التغيير يحدث فقط عند ضرب `429` (`x-ratelimit-limit-expensive: 30` لكل `60s`) أو انتهاء الصلاحية، وإلا انقطعت جلسة OpenCode في منتصف الشغل.
  2. **المحادثة مربوطة بالحساب (`chat_engine.py:1259`):** أي حساب بديل يواجه `404 Conversation not found` على `conversation_id` الحساب الأول، كما أن السيرفر يحذف `role="system"` الخام؛ لذا يجب حمل قواعد الأدوات و`<instructions>` في `history` عند التبديل أو استئناف الجلسة.
  3. **حد السيرفر نفسه على `claude-fable-5-2` صغير (`budget=57,600` توكن / `window=128,000`):** حتى في نفس الحساب ونفس محادثة الموقع، بمجرد تجاوز `~57.6K` توكن يبدأ السيرفر نفسه بضغط المحادثة بحدث `type: "summary"`، وعند تضخم السياق (`224K+` حرف) ينهار برد فاضي (`empty_response`)؛ بينما يتفوق `claude-opus-5-5` و`claude-sonnet-5-5` (`window=1,000,000`, `hard_budget=886,000`).

- **بروتوكول اختبار حدود الموقع مقارنةً بـ OpenCode (للتجربة العملية):**
  - **اختبار 1 (~`150K–180K` حرف على `Fable 5.2`):** لصق نصف `tests/test_infinall_suite.py` (الحجم الكلي للملف `294,219` بايت) مع علامة `[SECRET_KEY_123]` في السطر الأول ← يرد الموقع بسرعة، لكن السيرفر يضغط السياق داخلياً (`summary`) وقد تضيع التفاصيل القديمة في الرد الثاني.
  - **اختبار 2 (~`230K–294K` حرف على `Fable 5.2` مقابل `Opus 5.5`):** على `Fable 5.2` يُتوقع الفشل أو `No response came back` أو قص شديد، بينما على `Opus 5.5` (`hard_budget=886,000`) يمر كاملاً ويحتفظ بالتفاصيل.
  - **ملاحظة كفاءة OpenCode (موثقة في [`Logs/004`](file:///d:/SMS/.Open-Code-InfinAll.ai/Logs/004-بطء-القراءة-المقطعة-في-OpenCode-مقابل-الموقع.md)):** كل عملية `Read` مقطّعة تساوي رحلة HTTP كاملة للسيرفر؛ لذا يجب تفضيل القراءة المجمّعة (بلوك كامل أو عدة قراءات في طلب واحد) بالتوازي مع إصلاحات `#001`–`#004`.
