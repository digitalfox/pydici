# Pydici Architecture

Pydici is a Django web application that helps consulting/IT services companies
manage their full business cycle: commercial leads (from detection to won/lost),
a simple CRM, workforce planning/forecasting, timesheet & margin control,
billing (client/supplier/internal), and expense reimbursement.

This document is meant to help a contributor understand how
the application is organized before making changes.

## Technology stack

| Component | Description |
| --- | --- |
| Language | Python >= 3.11 |
| Web framework | Django 5.2.x (MVC, server-rendered templates, no SPA framework) |
| Database | MariaDB (`mysqlclient`) |
| Cache | Memcached (`pymemcache`), two caches: `default` and `select2` |
| Task queue | Celery 5 + Redis broker, `django-celery-beat` (DB scheduler), `django-celery-results` (django-db backend) |
| Frontend | Bootstrap 5.3 with `crispy-forms`, `django-tables2` + `django-datatables-view` (server-side tables), `django-select2`, D3 + billboard.js (graphs), PivotTable.js + Plotly renderers, htmx, mermaid |
| PDF | `WeasyPrint` (bills, timesheet reports) and ghostscript (for PDF/A compliance) |
| Optimization | Google OR-Tools CP-SAT (staffing/PDC optimization in `staffing/optim.py`) |
| Machine learning (optional) | scikit-learn (lead state prediction, tag suggestion, similarity — `leads/learn.py` |
| Notifications | Mails and Telegram bot (separate process, `python-telegram-bot`) |
| Audit | `django-auditlog` on Lead, Activity, Mission, Expense, ClientBill, InternalBill |
| Tags | `taggit` extended with pydici-specific `Tag`/`TaggedItem` models (categories, levels, natures) |
| i18n | English and French available, translations in `locale/` |

License: AGPL v3+.

## Repository layout

```
pydici/                  # project root
├── manage.py
├── pydici/              # Django project package 
│   ├── urls.py          # root URL dispatcher: mounts all app URL modules
│   ├── wsgi.py
│   ├── pydici_celery.py # Celery app + autodiscover + task-failure mail
│   └── settings/        # split-settings package
├── core/                # app: shared concerns
├── crm/                 # app: third parties (companies, clients, contacts...)
├── people/              # app: consultants, rate objectives
├── leads/               # app: commercial leads + activities
├── staffing/            # app: missions, staffing forecast, timesheets, holidays
├── billing/             # app: client/supplier/internal bills + PDFs
├── expense/             # app: expense reimbursement workflow
├── bot/                 # Telegram bot (standalone process, not a Django app)
├── templates/           # global templates (base, per-app subdirs)
├── static/              # collectstatic output (gitignored)
├── media/               # pydici static css, js and image assets. It should belongs to static dir. It's an initial design error.
├── data/                # filesystem storage (gitignored) for uplodaed document data
├── locale/              # i18n .po/.mo files
├── scripts/             # maintenance SQL/python scripts
├── docker-compose.yml   # dev stack: mariadb + memcached + redis + django + celery + bot
├── run-test.sh          # convient script to run tests
└── .github/workflows/pythonapp.yml  # CI: migration check + docker tests
```

## Modules

Pydici modules are represented by a django app. Each app
follows the same layout: `models.py`, `views.py`, `urls.py`, `forms.py`,
`tables.py` (django-tables2), `filters.py` (for django-filters related code), `factories.py` (factory_boy for sample data),
`tasks.py` (celery), `admin.py`, `tests.py`, `migrations/`.

## Development & testing

**Dev stack** (`docker-compose up`): mariadb (db `pydici`, user/pydici),
memcached, redis, django (`runserver_plus :8888`), celery worker, bot. All services
mount `.` at `/code`.

**Tests**:
- Each app has a single `tests.py`
- Run: `./run-test.sh` (inside the compose container).
- CI (`.github/workflows/pythonapp.yml`) runs two jobs:
  1. `check_migrations` — `./manage.py makemigrations --check`
     (with a minimal `local.py` containing `SECRET_KEY='test'`);
  2. `build_and_test` — `docker compose up -d`, `chown` data dirs, then
     `run-test.sh` inside the container.

**i18n**: `i18n.sh` (inside the compose container) to update gettext message and compile gettext file

**third party packages**:
splitted in 3 files:
- `requirements.txt`: mandatory dependencies
- `requirements-sklearn.txt`: optional dependancies for machine learning features
- `requirements-dev.txt`: dependencies for testing and dev only. Not required in production.
