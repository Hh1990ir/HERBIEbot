# استقرار (Deployment) — LANDING

> ⚠️ این لندینگ **مستقل** از هربی است. آن را روی سرور/پورت هربی (۸۰۰۰) مستقر نکنید. پورت پیش‌فرض `4321` است.

## گزینهٔ ۱ — داکر (توصیه‌شده)

```bash
cd LANDING
copy .env.example .env      # سپس ADMIN_PASSWORD و SESSION_SECRET را تغییر دهید

docker compose up -d --build
# لندینگ:  http://localhost:4321
# پنل:     http://localhost:4321/admin
docker compose logs -f landing
```

داده‌ها در ولوم `landing-data` (مسیر `/app/data` در کانتینر) ذخیره و پایدار می‌مانند.

### بدون compose
```bash
docker build -t herby-landing:latest .
docker run -d --name herby-landing -p 4321:4321 \
  --env-file .env -v landing-data:/app/data herby-landing:latest
```

## گزینهٔ ۲ — اجرای مستقیم با Node (بدون داکر)

```bash
npm install
npm run build      # ساخت فرانت با Vite در dist/
npm start          # اجرای سرور روی LANDING_PORT
```

## متغیرهای محیطی
از `.env` خوانده می‌شوند:
| کلید | توضیح |
|---|---|
| `LANDING_PORT` | پورت سرور (پیش‌فرض ۴۳۲۱ — هرگز ۸۰۰۰) |
| `ADMIN_USER` / `ADMIN_PASSWORD` | ورود پنل ادمین |
| `SESSION_SECRET` | کلید تصادفی بلند سشن |
| `DB_PATH` | مسیر فایل SQLite |
| `SESSION_TTL_HOURS` | عمر سشن (ساعت) |
| `TRACK_VISITS` | ثبت بازدید (`true`/`false`) |

## نکات امنیتی عملیاتی
- پیش از استقرار عمومی، `ADMIN_PASSWORD` و `SESSION_SECRET` را از پیش‌فرض تغییر دهید.
- فایل `.env` هرگز نباید در گیت/ایمیج قرار بگیرد (در `.dockerignore` و `.gitignore` هست).
- پشت یک ریورس‌پروکسی با HTTPS و در صورت نیاز محدودسازی IP برای `/admin`.
- ولوم `data/` را پشتیبان‌گیری کنید.

## وضعیت این پاس
فایل‌های استقرار (Dockerfile، Compose، Dockerfile-ignore و این راهنما) **ساخته شدند**، اما هیچ استقرار زنده / push / انتشار عمومی انجام نشده است — این کار نیازمند مجوز صریح شماست.
