# استقرار هربی روی Runflare (GitHub → Auto Pull)

این پروژه برای اجرای کانتینری روی Runflare آماده شده است:

- `Dockerfile` برنامه را با `uvicorn` روی پورت `${PORT:-8000}` اجرا می‌کند.
- `scripts/docker_entrypoint.sh` پیش از بالا آمدن سرور، `alembic upgrade head` را اجرا می‌کند تا جدول‌های پایگاه داده ساخته شوند.
- مخزن GitHub: <https://github.com/Hh1990ir/h9.ir> (شاخه `main`)

> **مهم درباره پل ایتا وب:** هربی پیام‌های گروه واقعی ایتا را از طریق حساب واردشدهٔ شما در `web.eitaa.com` می‌خواند و همان‌جا پاسخ می‌دهد. این کار به مرورگر Chrome/Edge و پروفایل ورود شما روی رایانهٔ خودتان نیاز دارد و داخل کانتینر Runflare قابل اجرا نیست. بنابراین:
> - **روی Runflare:** سرور FastAPI، داشبورد، وب‌هوک ورودی و پایگاه داده PostgreSQL اجرا می‌شوند. موتور هوش مصنوعی یکپارچهٔ محلی (Ollama + Gemma 4) است و داخل کانتینر ابری معمولاً Ollama در دسترس نیست؛ بنابراین چت/عامل فقط وقتی کار می‌کند که `OLLAMA_BASE_URL` به یک سرور Ollama قابل‌دسترس اشاره کند. سرویس تصویرسازی NVIDIA NIM جداست و به چت/عامل ربطی ندارد.
> - **روی رایانهٔ محلی:** پل `scripts/eitaa_bridge.py` را با `EITAA_BRIDGE_API_BASE=https://<your-runflare-domain>` اجرا کنید تا پیام‌های گروه را به سرور Runflare بفرستد و اقدام‌های صف‌شده را داخل ایتا اجرا کند. (اگر سرور و پل هر دو محلی هستند، نیازی به Runflare نیست.)

## گام‌به‌گام اتصال GitHub به Runflare (Auto Pull)

1. وارد حساب Runflare خود شوید و یک پروژه بسازید.
2. یک سرویس جدید از نوع **Docker** (یا FastAPI) ایجاد کنید و گزینهٔ **Alpha Deploy** را در صورت نمایش انتخاب کنید.
3. در بخش «اتصال به مخزن گیت» یکی از دو روش را انتخاب کنید:
   - **GitHub OAuth App (پیشنهادی):** حساب GitHub را Authorize کنید و مخزن `Hh1990ir/h9.ir` و شاخه `main` را انتخاب کنید.
   - **GitHub کلاسیک:** آدرس `https://github.com/Hh1990ir/h9.ir` و branch `main` (و در صورت خصوصی بودن، توکن GitHub) را وارد کنید.
4. گزینهٔ **دریافت خودکار / Auto Pull** را فعال کنید. از این پس هر `git push` روی شاخهٔ `main` به‌طور خودکار روی Runflare دیپلوی می‌شود.
5. در تنظیمات سرویس، متغیرهای محیطی را از روی `deploy/runflare.env.example` وارد کنید (حداقل `DATABASE_URL`، `DASHBOARD_SECRET`، `ENCRYPTION_KEY`). هرگز فایل `.env` را در گیت قرار ندهید.
6. پورت سرویس `8000` است (Dockerfile و entrypoint متغیر `PORT` را هم پشتیبانی می‌کنند). آدرس سلامت: `https://<domain>/health` و داشبورد: `https://<domain>/dashboard`.

## متغیرهای محیطی ضروری روی Runflare

| متغیر | توضیح |
|-------|-------|
| `DATABASE_URL` | آدرس PostgreSQL رانفلر به شکل `postgresql+asyncpg://user:pass@host:port/db` (درایور `asyncpg` در `requirements.txt` هست). |
| `DASHBOARD_SECRET` | رمز قوی و جدید برای ورود به داشبورد (مقدار پیش‌فرض را عوض کنید). |
| `ENCRYPTION_KEY` | کلید ۳۲ کاراکتری امن. |
| `OLLAMA_ENABLED` | موتور چت/عامل یکپارچه فقط Ollama محلی است. روی Runflare مقدار `false` (چون Ollama محلی در دسترس نیست) و چت/عامل صادقانه «فعال نیست» گزارش می‌دهد؛ برای استفاده باید `OLLAMA_BASE_URL` به سرور Ollama قابل‌دسترس اشاره کند. |
| `OLLAMA_MODEL` | مدل محلی، پیش‌فرض `gemma4:e4b-it-qat`. |
| `OLLAMA_THINK` | پیش‌فرض `false` (حالت تفکر Gemma 4 خاموش برای پاسخ سریع‌تر فارسی). |
| `NVIDIA_API_KEY` | فقط برای سرویس جدای تصویرسازی NVIDIA NIM (FLUX.2 Klein)؛ به چت/عامل ربطی ندارد و اختیاری است. |
| `EITAA_BRIDGE_AUTOSTART` | `false` (پل ایتا وب محلی اجرا می‌شود). |
| `EITAA_BRIDGE_ENABLED` | اگر نمی‌خواهید کارت پل روی سرور ابری نمایش داده شود `false`، در غیر این صورت `true`. |
| `STARTUP_BROADCAST_ENABLED` / `SHUTDOWN_BROADCAST_ENABLED` | `false` تا هر ری‌استارت کانتینر پیام همگانی در گروه واقعی نفرستد. |
| `DEPLOYMENT_MODE` | `webhook` |

## روش جایگزین: Runflare CLI

اگر CLI رانفلر را نصب دارید:

```bash
runflare login
runflare deploy
```

سپس پروژه/سرویس Docker ساخته‌شده را انتخاب کنید. (نصب CLI روی ویندوز از `https://get.runflare.com/install.bat` انجام می‌شود و به دسترسی Administrator نیاز دارد.)

## عیب‌یابی سریع

- **کانتینر بلافاصله خارج می‌شود:** لاگ استقرار را ببینید؛ معمولاً `DATABASE_URL` اشتباه است یا migration با خطا مواجه شده است.
- **خطای اتصال به پایگاه داده:** مطمئن شوید آدرس با `postgresql+asyncpg://` شروع می‌شود و دیتابیس از پنل Runflare ساخته شده است.
- **Auto Pull کار نمی‌کند:** در Runflare اتصال GitHub و شاخه `main` را بررسی کنید و یک commit جدید push کنید.
- **پاسخ گروه‌ها نمی‌آید:** پل محلی باید در حال اجرا باشد و `EITAA_BRIDGE_API_BASE` روی دامنهٔ عمومی Runflare تنظیم شده باشد.
