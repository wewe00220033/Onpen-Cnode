# 📘 تعليمات تشغيل واستخدام `Infinall AI (:8024)` × `Claude Fable 5.2 Max`

> هذا المجلد هو المرجع العملي السريع لأي مستخدم أو وكيل AI (`Antigravity` أو غيره) يدخل على مجلد [`D:\SMS\.Open-Code-InfinAll.ai`](file:///D:/SMS/.Open-Code-InfinAll.ai) وعايز يعرف يشغّل الكوبري إزاي، ويستخدم **`🔥 Claude Fable 5.2 (Infinall) Max`** إزاي من واجهة OpenCode أو من سطر الأوامر (`opencode-cli.exe`)، ويتعاون معاه في التصميم والمراجعة.

---

## 📂 محتويات المجلد

1. [**`01_دليل_التشغيل_والفحص.md`**](file:///D:/SMS/.Open-Code-InfinAll.ai/%D8%AA%D8%B9%D9%84%D9%8A%D9%85%D8%A7%D8%AA_%D8%A7%D9%84%D8%AA%D8%B4%D8%BA%D9%8A%D9%84/01_%D8%AF%D9%84%D9%8A%D9%84_%D8%A7%D9%84%D8%AA%D8%B4%D8%BA%D9%8A%D9%84_%D9%88%D8%A7%D9%84%D9%81%D8%AD%D8%B5.md)
   - تشغيل وإيقاف كوبري `:8024` بأمان (`Graceful Drain`)، فحص `/health` والحسابات، تجديد التوكنات، وتشغيل حزمة الاختبارات.
2. [**`02_طريقة_استخدام_فابل_5_2_في_OpenCode.md`**](file:///D:/SMS/.Open-Code-InfinAll.ai/%D8%AA%D8%B9%D9%84%D9%8A%D9%85%D8%A7%D8%AA_%D8%A7%D9%84%D8%AA%D8%B4%D8%BA%D9%8A%D9%84/02_%D8%B7%D8%B1%D9%8A%D9%82%D8%A9_%D8%A7%D8%B3%D8%AA%D8%AE%D8%AF%D8%A7%D9%85_%D9%81%D8%A7%D8%A8%D9%84_5_2_%D9%81%D9%8A_OpenCode.md)
   - الطريقة الصحيحة لاستعمال `Claude Fable 5.2 (Infinall) Max` من الـ UI ومن CLI (`opencode-cli.exe`)، اختيار `--agent plan` vs `--agent build`، قيود السياق (`57.6K` توكن)، وأسلوب التعاون الثنائي (`Co-Design -> Implementation -> Forensic Review`).
3. [**`03_سجل_تجربة_ترقية_إشعارات_Antigravity.md`**](file:///D:/SMS/.Open-Code-InfinAll.ai/%D8%AA%D8%B9%D9%84%D9%8A%D9%85%D8%A7%D8%AA_%D8%A7%D9%84%D8%AA%D8%B4%D8%BA%D9%8A%D9%84/03_%D8%B3%D8%AC%D9%84_%D8%AA%D8%AC%D8%B1%D8%A8%D8%A9_%D8%AA%D8%B1%D9%82%D9%8A%D8%A9_%D8%A5%D8%B4%D8%B9%D8%A7%D8%B1%D8%A7%D8%AA_Antigravity.md)
   - سجل عملي كامل للجلسة المشتركة بين `Antigravity` و`Claude Fable 5.2 Max` لتحويل أداة إشعارات Antigravity IDE إلى معمارية ديناميكية صامدة ضد التحديثات.

---

## 🔗 ملفات مرجعية أساسية في الجذر
- الإعدادات الحية للكوبري: [`infinall_bridge_config.json`](file:///D:/SMS/.Open-Code-InfinAll.ai/infinall_bridge_config.json)
- الدوسيه الفني الكامل للمزود: [`دوسيه-مزود-infinall.md`](file:///D:/SMS/.Open-Code-InfinAll.ai/%D8%AF%D9%88%D8%B3%D9%8A%D9%87-%D9%85%D8%B2%D9%88%D8%AF-infinall.md)
- سجل جلسات التعاون والمراجعات: [`FABLE_COLLAB_LOG.md`](file:///D:/SMS/.Open-Code-InfinAll.ai/FABLE_COLLAB_LOG.md)
- إعدادات OpenCode العامة: [`opencode.json`](file:///C:/Users/USER/.config/opencode/opencode.json)
