# SMW Studio — Stage 3

Sampkal Music World is a Flask-powered music learning platform.

## Included stages
- Stage 1: public landing page, responsive styling, animated sections and theme toggle.
- Stage 2: learner registration/login, separate admin login, role-based admin portal, Super Admin management.
- Stage 3: course CRUD, course thumbnails, free/premium pricing, publishing controls, lesson management and lesson media uploads.

## Requirements
- Python 3.10+
- Windows, macOS or Linux

## Setup (Windows PowerShell)
```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
Copy-Item .env.example .env
```
Edit `.env` and set a long random `SECRET_KEY`, then run:
```powershell
python app.py
```
In a second terminal (activate `.venv` again), create the first Super Administrator:
```powershell
flask --app app create-superadmin
```

Open `http://127.0.0.1:5000`.
- Public course catalogue: `/courses`
- Administrator login: `/admin/login`
- Admin dashboard: `/admin`
- Course management: `/admin/courses`

## Course management
Administrators and Content Managers can create, view, edit, publish/unpublish and delete courses. They can set Free or Premium access and a one-time price in Naira. Lessons can be added, edited, reordered using their display-order field, deleted, and uploaded with video, audio, image or document resources. Supported uploads:
- Course thumbnail: PNG, JPG, JPEG, WEBP
- Lesson video: MP4, WEBM, MOV
- Lesson audio: MP3, WAV, OGG, M4A
- Lesson resources: PDF, DOC, DOCX, PPT, PPTX

The default maximum request/upload size is 500 MB (`MAX_CONTENT_LENGTH` in `app.py`). Uploaded files are stored in `static/uploads/`. Keep this folder on persistent storage when deploying.

## Existing Stage 1 database
Stage 3 runs additive SQLite migrations. To retain existing data, copy the Stage 1/2 `instance/smw_studio.db` into this project's `instance` folder before first launch. Do not replace it with an empty database.

## Important boundaries
- Stage 3 stores premium course prices but does not process payments. Paystack and verified course purchases are Stage 5.
- Until Stage 5, premium course lesson content and media are not shown publicly; only explicitly marked preview lessons are visible.
- A course with purchase records cannot be permanently deleted, protecting transaction history; unpublish it instead.
- SQLite and local uploads need persistent storage in production. A temporary deployment filesystem can lose both after redeploy/restart.
- Change the development secret key before deployment and run with debug disabled.
