# راهنمای راه‌اندازی هربی روی ویندوز

این راهنما مکمل [`README.md`](README.md) است.

## ۱. پیش‌نیازها

- Python 3.11 یا بالاتر (روی این سیستم Python 3.14 در `C:\Python314`)
- Node.js 18 یا بالاتر (فقط برای ساخت دارایی‌های داشبورد؛ خروجی ساخته‌شده در `app/static/` قرار دارد)
- Ollama (برای چت هوش مصنوعی) — مدل پیش‌فرض: `gemma4:e4b-it-qat`
- محیط مجازی آماده در `C:\HerbY\.venv`

## ۲. نصب وابستگی‌ها (اگر `.venv` را از نو می‌سازید)

```bat
cd /d C:\HerbY
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

برای بازسازی دارایی‌های داشبورد (CSS/JS/فونت‌های وزیرمتن و لاله‌زار/Three.js) پس از تغییر در `web/`:

```bat
cd /d C:\HerbY
npm install
node scripts\build_dashboard.mjs
node scripts\build_dashboard.mjs --check
```

> در PowerShell اگر `npm` مسدود بود از `cmd /c "npm.cmd install"` و `cmd /c "npm.cmd run build"` استفاده کنید. خروجی در `app/static/` و `app/static/fonts/` نوشته می‌شود و بدون CDN/اینترنت در زمان اجرا سرو می‌شود. سرور در حال اجرا باید بعد از ساخت مجدد ری‌استارت شود تا مرورگر نسخهٔ تازه را بگیرد (ری‌استارت خودکار انجام نشود چون اعلان‌های شروع/خاموشی به گروه‌های واقعی ایتا صف می‌شوند).

## ۳. تنظیم `.env`

فایل `.env` باید شامل این مقادیر باشد:

```env
MESSAGING_PLATFORM=eitaa
BOT_USERNAME=hhyour-dashboard-secret
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=gemma4:e4b-it-qat
OLLAMA_ENABLED=true
OLLAMA_NUM_CTX=4096
OLLAMA_THINK=false
EITAA_PARSE_MODE=html
EITAA_BOLD=true
# اختیاری: رمز مخصوص وب‌هوک چت‌بات (خالی = همان DASHBOARD_SECRET)
EITAA_WEBHOOK_SECRET=
# پل دریافت/ارسال واقعی از ایتا وب (Eitaa Web Bridge) — حساب عادی شما
EITAA_BRIDGE_ENABLED=true
EITAA_BRIDGE_AUTOSTART=false
EITAA_BRIDGE_POLL_INTERVAL=2
# پیوی‌ها: نبض و ریلود سریع هر ۱ ثانیه تا پیام‌های خصوصی بلافاصله پاسخ بگیرند
EITAA_BRIDGE_PV_POLL_INTERVAL=1
EITAA_BRIDGE_PV_RELOAD_INTERVAL=1
# پل در هیچ شرایطی بسته نشود: در صورت بسته‌شدن مرورگر/از دست رفتن نشست، خودکار وصل می‌شود
EITAA_BRIDGE_KEEPALIVE=true
EITAA_BRIDGE_HEARTBEAT_INTERVAL=60
EITAA_BRIDGE_HEADLESS=true
EITAA_BRIDGE_WEB_URL=https://web.eitaa.com/
EITAA_BRIDGE_BROWSER_PATH=
EITAA_BRIDGE_PROFILE_DIR=
DATABASE_URL=sqlite+aiosqlite:///./herby.db
DASHBOARD_SECRET=your-dashboard-secret
API_HOST=0.0.0.0
API_PORT=8000
DEBUG=false
STARTUP_BROADCAST_ENABLED=true
SHUTDOWN_BROADCAST_ENABLED=true
```

## ۴. ساخت پایگاه داده

```bat
cd /d C:\HerbY
.\.venv\Scripts\python.exe -m alembic upgrade head
```

## ۵. اجرا

```bat
cd /d C:\HerbY
start_herby.bat
```

- داشبورد: `http://127.0.0.1:8000/dashboard`
- ورود مستقیم: `http://127.0.0.1:8000/dashboard?secret=your-dashboard-secret`
- مستندات: `http://127.0.0.1:8000/docs`
- سلامت: `http://127.0.0.1:8000/health`

## ۶. تست سریع

```bat
cd /d C:\HerbY
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\smoke_test.py --ai
```

## ۷. فعال‌سازی در گروه ایتا

1. حساب عادی ایتای خود را (که در پل ایتا وب وارد می‌شوید) در گروه عضو و برای اقدام‌های مدیریتی **مدیر** کنید.
2. از اطلاعات گروه، **لینک دعوت** یا آیدی عددی/یوزرنیم گروه را بردارید.
3. در داشبورد → «افزودن گروه ایتا» → شناسه را وارد یا از دکمهٔ «بارگذاری گفتگوهای ایتا» گروه را انتخاب کنید و گروه را اضافه کنید (در صورت انتخاب از فهرست، اتصال خودکار انجام می‌شود).
4. در صفحه گروه، در کارت **«🌉 پل ایتا وب»** گفتگوی همین گروه را انتخاب و «اتصال این گروه به گفتگو» را بزنید (اگر پل خاموش است از همان کارت شروع کنید).
5. روی «ارسال پیام تست» بزنید؛ پیام در صف پل قرار می‌گیرد و از حساب شما در گروه فرستاده می‌شود. گروه تازه تا تأیید واقعی اتصال، «نامشخص» نمایش داده می‌شود؛ فقط نتیجهٔ واقعی پل موفقیت را تأیید می‌کند.

## ۸. فعال‌سازی چت‌بات داخل گروه

1. در داشبورد روی گروه موردنظر کلیک کنید و کارت **«🤖 چت‌بات داخل گروه»** را باز کنید.
2. تنظیمات پیشنهادی را انتخاب و ذخیره کنید: چت‌بات روشن، حالت **ریپلای/منشن/نام هربی**، پیشوند `هربی`، اجرای دستورها فعال، پاسخ Ollama فعال، دستورهای مدیریتی فقط برای مدیران.
3. در همان کارت، **شبیه‌ساز پیام گروه** را امتحان کنید:
   - `قفل گروه` (با نقش مدیر) → قفل‌ها را در هربی ثبت می‌کند.
   - `آمار` → جدول ۲۴ ساعت اخیر و لیدربورد.
   - `هربی یک شعر کوتاه بگو` → پاسخ Ollama.
   - «ریپلای به هربی» → تست گفتگو با زمینه پیام قبلی.
4. برای دریافت واقعی پیام‌های گروه، در همان صفحه گروه کارت **«🌉 پل دریافت واقعی از ایتا وب»** را باز کنید:
   - روی **«🔑 باز کردن پنجره ورود ایتا وب»** بزنید؛ در پنجره کروم بازشده شماره تلفن، کد تأیید و (در صورت وجود) رمز دومرحله‌ای را خودتان وارد کنید.
   - پس از ورود، از لیست گفتگوها، گفتگوی همین گروه را انتخاب و **«🔗 اتصال این گروه به گفتگو»** را بزنید.
   - از این پس هربی داخل همان گروه به ریپلای‌ها، منشن‌ها، صدا زدن اسمش و دستورها جواب می‌دهد و ورود/خروج اعضا را با پیام خوشامد/خداحافظی اعلام می‌کند. برای اجرای بعدی، **«▶️ شروع دریافت در پس‌زمینه»** کافی است.
   - پیش‌نیاز: `playwright` (در `requirements.txt`) و نصب بودن Chrome یا Edge؛ نیازی به `playwright install` نیست. نشست ورود در `data/eitaa_bridge_profile` ذخیره می‌شود.
5. گزینه جایگزین (پل خارجی): هر پل/واسطی که پیام‌های گروه را می‌خواند می‌تواند رویدادها را به این آدرس بفرستد:
   `POST http://127.0.0.1:8000/api/v1/webhook/eitaa/{group_id}` با هدر `X-Herby-Secret` برابر `EITAA_WEBHOOK_SECRET` (یا `DASHBOARD_SECRET`).
   - **پل داخلی ایتا وب** جای API ایتایار را گرفته است: پیام‌ها/ریپلای‌ها/منشن‌ها و رویدادهای عضویت را با حساب خودتان می‌خواند، پاسخ‌ها را با **ریپلای واقعی** روی همان پیام می‌فرستد، اقدام‌های مدیریتی (قفل، بن، سکوت، اخراج، حذف، پین و…) را بومی اجرا می‌کند و هر ۶۰ ثانیه با فرستادن و حذف یک نقطه «.» ایتا وب را تازه می‌کند. بدون پل، چت‌بات فقط در شبیه‌ساز/داشبورد (و صف ارسال) کار می‌کند.
   - رویدادهای پل داخلی با `send_to_group: false` و `bridge: true` می‌رسند؛ پاسخ وب‌هوک شامل `reply` و `actions` است و خود پل ریپلای واقعی را می‌فرستد و اقدام‌ها را اجرا می‌کند.
   - نمونه JSON، `curl` و رویدادهای `member_join` / `member_leave` در کارت چت‌بات و بخش «چت‌بات داخل گروه» در [`README.md`](README.md) آمده است.

جزئیات بیشتر و عیب‌یابی در [`README.md`](README.md).
