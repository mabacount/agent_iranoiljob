# مدل و اسکیمای جامع رزومه‌ها در سایت ایران اویل جاب (IranOilJob)

> **نسخه سند:** ۱.۰.۰  
> **دامنه سامانه:** `https://iranoiljob.com` | `https://api.iranoiljob.com`  
> **تاریخ تحلیل و اعتبارسنجی:** ۱۶ آبان ۱۴۰۵ (نوامبر ۲۰۲۶)  
> **محیط بازرسی:** پنل مدیریت ایران اویل جاب (`/admin/job-management/cv`)  

---

## ۱. معماری احراز هویت و دسترسی ادمین (Authentication)

سیستم مدیریت پلتفرم ایران اویل جاب بر پایه معماری **Single Page Application (Angular)** و بک‌اند **ASP.NET Core REST API** با توکن JWT توسعه یافته است.

### فرایند ورود ادمین (Admin Login Flow)
* **صفحه وب لاگین ادمین:** `https://iranoiljob.com/admin/login`
* **آدرس اندپوینت احراز هویت:** `POST https://api.iranoiljob.com/api/fa/account/login`
* **هدرهای ارسالی:** `Content-Type: application/json`
* **بدنه درخواست (Payload):**
  ```json
  {
    "username": "admin@example.com",
    "password": "<admin_password>"
  }
  ```
* **پاسخ لاگین:**
  ```json
  {
    "token": {
      "accessToken": "<redacted_jwt_access_token>",
      "refreshToken": "<redacted_refresh_token>",
      "expiresIn": 86400
    },
    "user": {
      "id": "61d7f170-a3be-411b-a1d6-4e5db7eaee2d",
      "userName": "admin@example.com",
      "role": "Admin",
      "name": "ادمین ایران اویل جاب"
    },
    "success": true
  }
  ```
* **هدر الزامی فراخوانی‌های ادمین:**
  ```http
  Authorization: Bearer <accessToken>
  ```

---

## ۲. وضعیت‌ها و چرخه حیات رزومه (Status Enum & Lifecycle)

بر اساس بازرسی مستقیم بسته Angular Admin (`chunk 522`) و پاسخ اندپوینت آمار رزومه‌ها (`statusStatistics`):

| کد وضعیت (`Status`) | عنوان در پنل ادمین | کلید انگلیسی | تعداد فعال در دیتابیس | توضیحات چرخه کار |
| :---: | :--- | :--- | :---: | :--- |
| **-** | **همه** | `All` | ۴۳,۲۲۶ | کل رزومه‌های ثبتی در پایگاه داده |
| **`60`** | **بررسی نشده** | `NotReviewed` | **۷۳** | **هدف اصلی اتوماسیون (نیازمند استخراج و بررسی)** |
| **`30`** | **در انتظار پاسخ کاربر** | `AwaitingUserAnswer` | ۱,۷۳۳ | ارسال پیام جهت تکمیل نقص اطلاعات |
| **`40`** | **در انتظار تایید** | `AwaitingConfirmation` | ۴ | در صف بررسی میانی |
| **`50`** | **در انتظار تایید نهایی** | `AwaitingFinalConfirmation` | ۴۹ | نیازمند تایید سرپرست |
| **`10`** | **تایید شده** | `AdminApproved` | ۳۶,۰۱۱ | رزومه‌های نهایی و فعال روی سایت |
| **`20`** | **رد شده** | `AdminRejected` | ۵,۳۵۶ | رزومه‌های رد صلاحیت شده |

---

## ۳. اندپوینت‌های کلیدی REST API

تمام مسیرهای API در دامنه زیر سرویس‌دهی می‌شوند: `https://api.iranoiljob.com/api/fa`

### ۱. دریافت لیست رزومه‌های بررسی‌نشده (Indexing Queue)
* **متد:** `GET`
* **آدرس:** `/Resume?Page={page}&PageSize={pageSize}&Status=60&SortDirection=desc&SortColumn=Id`
* **پارامترهای کلیدی:**
  * `Status=60`: فیلتر رزومه‌های بررسی‌نشده
  * `SortColumn=Id` و `SortDirection=desc`: دریافت جدیدترین رزومه‌ها به ترتیب نزولی
* **پاسخ:** شامل `data.result` (آرایه خلاصه رزومه‌ها) و `data.totalCount` (تعداد کل).

### ۲. استعلام جزئیات کامل و شناسنامه یک رزومه
* **متد:** `GET`
* **آدرس:** `/Resume/GetById?Id={resume_id}`
* **پاسخ:** آبجکت جامع شامل اطلاعات کارجو، مشخصات فرم، سوابق شغلی و تحصیلی، مهارت‌ها و پیوست‌ها.

### ۳. دانلود فایل رزومه آپلودشده اصلی کارجو (Uploaded PDF)
* **متد:** `GET`
* **آدرس:** `/resume/download/{attachment_id}`
* **هدرها:** `Authorization: Bearer <accessToken>`
* **نوع خروجی:** باینری فایل اصلی (`application/pdf` با هدرهای استاندارد).

### ۴. دانلود گزارش استاندارد رزومه‌ساز ایران اویل جاب
* **متد:** `GET`
* **آدرس:** `/resume/GetReport/{resume_id}`
* **هدرها:** `Authorization: Bearer <accessToken>`
* **نوع خروجی:** فایل PDF تولیدشده توسط سیستم ایران اویل جاب.

### ۵. به‌روزرسانی فیلدهای رزومه کارجو
* **متد:** `PUT`
* **آدرس:** `/Resume`
* **بدنه:** مدل کامل رزومه با مقادیر اصلاح‌شده.

---

## ۴. مدل داده و ساختار اشیاء (Data Schema)

```mermaid
erDiagram
    RESUME ||--|| JOB_SEEKER : belongs_to
    RESUME ||--o{ EDUCATIONAL_RECORD : contains
    RESUME ||--o{ JOB_EXPERIENCE : contains
    RESUME ||--o{ ATTACHMENT : has

    RESUME {
        int id PK
        int status
        string occupationTitle
        float jobExperienceYear
        string stateTitle
        string cityTitle
        float lastWage
        float requestedWage
        datetime dateCreated
    }

    JOB_SEEKER {
        int id PK
        string firstName
        string lastName
        string englishName
        string nationalCode
        string mobile
        string email
        string linkedinAddress
        datetime birthdate
        int gender
    }

    ATTACHMENT {
        int id PK
        string originalFileName
        string generatedFileName
        int sizeInByte
        int type
    }

    EDUCATIONAL_RECORD {
        int id PK
        string educationLocation
        string grade
        datetime startDate
        datetime endDate
    }

    JOB_EXPERIENCE {
        int id PK
        string title
        string location
        datetime startDate
        datetime endDate
        string description
    }
```

### ۱. فیلدهای کلیدی آبجکت `Resume`
- `id`: شناسه یکتای رزومه عددی (مثال: `127127`).
- `status`: وضعیت سیستمی (مثال: `60` برای بررسی‌نشده).
- `occupationTitle`: عنوان شغل درخواستی (مثال: `"مترجم و مسئول دفتر"`).
- `jobExperienceYear`: سابقه کار محاسبه‌شده به سال (مثال: `8.1`).
- `lastWage` / `requestedWage`: آخرین حقوق و حقوق درخواستی.
- `stateId` / `stateTitle`: استان محل سکونت (مثال: `"خوزستان"`).
- `cityId` / `cityTitle`: شهر محل سکونت (مثال: `"اهواز"`).
- `canWorkOutsideHomeTown`: امکان کار خارج از شهر (بولین).

### ۲. فیلدهای کلیدی آبجکت `JobSeeker` (پروفایل شخصی کارجو)
- `firstName` و `lastName`: نام و نام خانوادگی به فارسی.
- `englishName`: نام لاتین ثبت‌شده.
- `nationalCode`: کد ملی کارجو (۱۰ رقمی).
- `birthdate`: تاریخ تولد میلادی.
- `gender`: جنسیت (`10` برای آقا، `20` برای خانم).
- `mobile`: شماره تماس (در صورتی که در سایت خالی باشد، توسط دستیار از فایل PDF استخراج می‌شود).
- `email`: پست الکترونیکی (در صورت خالی بودن، از PDF استخراج می‌شود).
- `linkedinAddress`: نشانی لینکدین.

### ۳. فیلدهای آبجکت `attachments` (فایل‌های پیوست رزومه)
- `id`: شناسه یکتای پیوست (`attachment_id` مورد استفاده در اندپوینت دانلود).
- `originalFileName`: نام اولیه فایل ارسالی کارجو (مثال: `"Alireza_Alvanipour.pdf"`).
- `generatedFileName`: نام ذخیره‌شده فایل در استوریج سرور.
- `sizeInByte`: حجم دقیق فایل به بایت.

---

## ۵. نگاشت فیلدهای اتوماسیون (Automation Field Mapping Matrix)

در هنگام بررسی هوشمند، موتور هوش مصنوعی لوکال فیلدهای استخراج‌شده از PDF را با فیلدهای دیتابیس مقایسه می‌کند:

| نام فیلد در دیتابیس | مسیر در API | نوع داده | منبع استخراج در PDF | سیاست حل مغایرت |
| :--- | :--- | :--- | :--- | :--- |
| **شماره موبایل** | `jobSeeker.mobile` | String (11 رقمی) | هدر رزومه، بخش Contact | در صورت خالی بودن، تکمیل خودکار (`AUTO_FILL`) |
| **ایمیل** | `jobSeeker.email` | String | هدر رزومه، بخش Contact | در صورت خالی بودن، تکمیل خودکار (`AUTO_FILL`) |
| **مقطع تحصیلی** | `lastEducationalRecord.grade` | String / Enum | بخش Education | در صورت تضاد، نیازمند تصمیم اپراتور (`CONFLICT`) |
| **سابقه کار (سال)** | `jobExperienceYear` | Float | بخش Experience | در صورت تضاد، نیازمند تصمیم اپراتور (`CONFLICT`) |
| **عنوان شغلی** | `occupationTitle` | String | عنوان و تجارب کاری | پیشنهاد اصلاح در صورت مغایرت |
| **مهارت‌ها** | `skills` | Array / Text | بخش Skills & Software | تکمیل خودکار فیلدهای خالی |
