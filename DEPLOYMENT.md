# ML Studio: Production Deployment Guide

This guide provides authoritative, end-to-end instructions for deploying **Intelligent ML Studio** to production using **Supabase** for backend database and object storage, and **Vercel** for the frontend application:

- **Frontend (SPA):** [Vercel](https://vercel.com) (React 18 + Vite, Edge CDN, Global SSL)
- **Database (PostgreSQL):** [Supabase Managed PostgreSQL](https://supabase.com/database) (Row Level Security, ACID Transactions, Connection Pooling)
- **Shared Object Storage:** [Supabase S3-Compatible Storage](https://supabase.com/docs/guides/storage/s3/compatibility) (Dataset uploads, model artifacts, HMAC manifests)
- **Backend Compute (FastAPI Web API & Durable ML Worker):** Cloud Container / Compute Runtime ([Render](https://render.com), [Fly.io](https://fly.io), [Railway](https://railway.app), or Docker VPS) connected directly to Supabase

---

## 🏗️ Architecture & Topology

```
+-----------------------------------------------------------------------------------+
|                                   USER BROWSER                                    |
+----------------------------------------+------------------------------------------+
                                         |
                   HTTPS (HTML/JS/Assets)| HTTPS API Requests (with JWT/CORS)
                                         v
+----------------------------------------+   +--------------------------------------+
|            VERCEL (Frontend)           |   |      BACKEND COMPUTE (FastAPI)       |
| - React 18 + Vite (SPA)                |   | - apps/backend/start.sh              |
| - apps/frontend/vercel.json            |   | - Uvicorn Server on $PORT            |
| - VITE_API_URL=https://api.yourdomain  |   | - Automatic Alembic Migrations       |
| - Edge CDN, Gzip/Brotli, SPA Rewrites  |   | - JWT Auth & Rate Limiting Guard     |
+----------------------------------------+   +------------------+-------------------+
                                                                |
                               +--------------------------------+--------------------------------+
                               |                                                                 |
                               | PostgreSQL SSL (Port 5432 / 6543)                              | S3-Compatible Storage API
                               v                                                                 v
+---------------------------------------------------------------+ +---------------------------------------------------------------+
|                 SUPABASE POSTGRESQL DATABASE                  | |                  SUPABASE S3 OBJECT STORAGE                   |
| - Canonical RBAC Schema (Users, Roles, Audit Logs)            | | - Bucket: 'ml-studio-artifacts'                               |
| - Durable Task Leases (FOR UPDATE SKIP LOCKED)                | | - Ingested Datasets (CSV, Parquet, Excel)                     |
| - Experiment Runs, Tournaments, Metrics & Passports           | | - Serialized Estimator Binaries & Model Signatures            |
| - Tamper-evident Audit Trails & Lineage DAGs                  | | - SHA-256 Checksums & Cryptographic HMAC Manifests           |
+-------------------------------+-------------------------------+ +-------------------------------+-------------------------------+
                                |                                                                 ^
                                | Polls Pending Tasks (SKIP LOCKED)                               | Reads Data & Persists Models
                                v                                                                 |
+-------------------------------------------------------------------------------------------------+
|                                 BACKEND COMPUTE (ML Task Worker)                                |
| - apps/backend: python -m app.tasks.worker                                                      |
| - Dedicated Process-Isolated Execution (ProcessPoolExecutor, Hard Timeouts & Auto-Recovery)     |
+-------------------------------------------------------------------------------------------------+
```

> [!NOTE]
> **Why is compute separated from Supabase?**
> Supabase is a Backend-as-a-Service providing PostgreSQL, Auth, Realtime, and S3-Compatible Storage. Machine learning workloads (training scikit-learn ensembles, cross-validation folds, SHAP explainability calculations, and durable worker loops) require a dedicated Python 3.11+ runtime. The FastAPI API server and ML Worker process run on a container host while pointing directly to Supabase as their persistence and storage engine.

---

## 🔑 Secret Key Generation

Before provisioning services, generate two distinct, cryptographically strong random secrets (minimum 32 characters) for production:

```bash
# In Python:
python -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(32)); print('ARTIFACT_SIGNING_KEY=' + secrets.token_urlsafe(32))"

# Or in Bash / OpenSSL:
openssl rand -hex 32
```

> [!CAUTION]
> In production (`ENV=production`), ML Studio enforces strict security hygiene invariants:
> - `JWT_SECRET` and `ARTIFACT_SIGNING_KEY` must each be at least 32 characters long.
> - Default or sample keys are rejected at startup.
> - `JWT_SECRET` and `ARTIFACT_SIGNING_KEY` **must be distinct** (key separation invariant).
> - Wildcard CORS (`*`) and `SEED_DEMO_DATA=true` are strictly forbidden.
> - Both the Web API and ML Task Worker **must share the exact same Supabase database and S3 bucket**.

---

## 📦 Part 1: Provision Supabase (Database & Object Storage)

### Step 1.1: Create a Supabase Project
1. Log in to your [Supabase Dashboard](https://supabase.com/dashboard).
2. Click **New Project**.
3. Choose your organization, assign a project name (e.g., `ml-studio-prod`), and generate a strong **Database Password** (store this securely).
4. Select the region closest to your compute and frontend (e.g., `us-east-1` or `eu-central-1`).
5. Click **Create new project** and wait for provisioning to complete.

### Step 1.2: Obtain PostgreSQL Connection String
1. Navigate to **Project Settings** (gear icon) → **Database**.
2. Scroll to the **Connection string** section and select the **URI** tab.
3. For persistent backend services with SQLAlchemy, select **Session mode (port 5432)** or **Direct connection (port 5432)**:
   ```text
   postgresql://postgres.[PROJECT-REF]:[YOUR-PASSWORD]@aws-0-[REGION].pooler.supabase.com:5432/postgres?sslmode=require
   ```
   *(Or direct: `postgresql://postgres:[YOUR-PASSWORD]@db.[PROJECT-REF].supabase.co:5432/postgres?sslmode=require`)*
4. Replace `[YOUR-PASSWORD]` with your database password. This string is your `DATABASE_URL`.

### Step 1.3: Create Storage Bucket for Artifacts
1. In the Supabase Dashboard, click **Storage** in the left sidebar.
2. Click **New bucket**.
3. Set **Bucket name** to: `ml-studio-artifacts`.
4. Keep **Public bucket** toggled **OFF** (ML Studio manages access control securely via S3 signatures and API streams).
5. Click **Save bucket**.

### Step 1.4: Generate Supabase S3 Credentials
Supabase Storage provides a built-in S3-compatible gateway:
1. Navigate to **Project Settings** → **Storage**.
2. Scroll down to **S3 Credentials**.
3. Click **New access key** (or **Generate credentials**).
4. Enter a description (e.g. `ml-studio-production`) and click **Create**.
5. Save the generated credentials immediately:
   - **Access Key ID:** e.g., `a1b2c3d4e5f6...`
   - **Secret Access Key:** e.g., `x8y9z0...`
   - **S3 Endpoint URL:** `https://[PROJECT-REF].supabase.co/storage/v1/s3`
   - **Region:** The region of your Supabase project (e.g. `us-east-1`, `eu-central-1`).

---

## ⚙️ Part 2: Environment Variables Reference

Configure these environment variables in your backend compute environment:

| Variable | Recommended Value / Example | Purpose |
| :--- | :--- | :--- |
| `ENV` | `production` | Enforces production security gates & validation |
| `PORT` | `8000` | Port for the Uvicorn web server |
| `DATABASE_URL` | `postgresql://postgres.[REF]:[PASS]@aws-0-[REGION].pooler.supabase.com:5432/postgres?sslmode=require` | Supabase PostgreSQL connection string |
| `AUTO_CREATE_TABLES` | `false` | Ensures schema is managed strictly via Alembic migrations |
| `SEED_DEMO_DATA` | `false` | Prohibited in production |
| `STORAGE_BACKEND` | `s3` | Enables cloud object storage for datasets and models |
| `S3_BUCKET_NAME` | `ml-studio-artifacts` | Supabase storage bucket name |
| `S3_ENDPOINT_URL` | `https://[PROJECT-REF].supabase.co/storage/v1/s3` | Supabase S3-compatible gateway URL |
| `S3_ACCESS_KEY_ID` | `[SUPABASE_S3_ACCESS_KEY]` | Supabase S3 Access Key ID |
| `S3_SECRET_ACCESS_KEY` | `[SUPABASE_S3_SECRET_KEY]` | Supabase S3 Secret Access Key |
| `S3_REGION_NAME` | `us-east-1` (or your project region) | Supabase project region |
| `JWT_SECRET` | *(Generated random secret ≥32 chars)* | Cryptographically signs session tokens |
| `ARTIFACT_SIGNING_KEY` | *(Generated random secret ≥32 chars)* | Signs model manifests & weights with HMAC-SHA256 |
| `BACKEND_CORS_ORIGINS` | `https://your-app.vercel.app` | Allowed origins (Vercel domain and custom domains) |
| `COOKIE_SAMESITE` | `none` | Cross-site cookie attribute for split Vercel + Backend domains |
| `COOKIE_SECURE` | `true` | Enforces HTTPS-only cookies (required with `none`) |

---

## 🚀 Part 3: Deploy Backend & Worker Compute

You can deploy the FastAPI Web API and Durable Task Worker to any container or Python PaaS host. Below are the steps for the two most popular options.

### Option A: Render (Web Service + Background Worker)

#### 1. Web API Service:
1. Log in to [Render Dashboard](https://dashboard.render.com) and click **New +** → **Web Service**.
2. Connect your GitHub repository.
3. Configure settings:
   - **Name:** `ml-studio-api`
   - **Root Directory:** `apps/backend`
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.lock`
   - **Start Command:** `./start.sh`
   - **Health Check Path:** `/health/ready`
4. In **Environment Variables**, add all keys from [Part 2](#️-part-2-environment-variables-reference).
5. Click **Deploy Web Service**.
6. When deployment finishes, note your Web Service URL (e.g. `https://ml-studio-api.onrender.com`).

#### 2. Background ML Worker Service:
1. Click **New +** → **Background Worker**.
2. Connect the same repository.
3. Configure settings:
   - **Name:** `ml-studio-worker`
   - **Root Directory:** `apps/backend`
   - **Runtime:** `Python 3`
   - **Build Command:** `pip install -r requirements.lock`
   - **Start Command:** `python -m app.tasks.worker`
4. Add the **same environment variables** (`ENV=production`, `DATABASE_URL`, `STORAGE_BACKEND=s3`, `S3_*`, `JWT_SECRET`, `ARTIFACT_SIGNING_KEY`).
5. Click **Deploy Background Worker**.

---

### Option B: Railway / Fly.io / Docker Compose

If hosting via Docker on a cloud VM or PaaS:

```yaml
# docker-compose.prod.yml snippet
version: "3.8"

services:
  web:
    build:
      context: ./apps/backend
      dockerfile: Dockerfile
    command: ./start.sh
    ports:
      - "8000:8000"
    env_file: .env.production
    restart: always

  worker:
    build:
      context: ./apps/backend
      dockerfile: Dockerfile
    command: python -m app.tasks.worker
    env_file: .env.production
    restart: always
```

---

## 👤 Part 4: Run Database Migrations & Bootstrap Admin

Once your backend compute service is deployed and has connectivity to Supabase Postgres:

### 1. Alembic Migrations
When `apps/backend/start.sh` executes on startup, it automatically executes `alembic upgrade head`.

If you prefer to run migrations manually from your local development machine:
```bash
cd apps/backend
export DATABASE_URL="postgresql://postgres.[REF]:[PASS]@aws-0-[REGION].pooler.supabase.com:5432/postgres?sslmode=require"
alembic upgrade head
```
Verify the tables (`users`, `experiments`, `models`, `durable_tasks`, `audit_logs`, etc.) are visible in the **Supabase Dashboard → Table Editor**.

### 2. Bootstrap Initial Administrator Account
Open the shell terminal of your running backend service (e.g., Render Web Service **Shell** tab or SSH into your container) and execute:

```bash
python -m scripts.bootstrap_admin --email admin@yourdomain.com --password "YourStrongPassword123!" --full-name "Lead Administrator"
```

Verify in Supabase Table Editor that the new record exists in the `users` table with `role: "admin"`.

---

## ⚡ Part 5: Deploy Frontend on Vercel

### Step 5.1: Import Project to Vercel
1. Log in to [Vercel Dashboard](https://vercel.com/dashboard).
2. Click **Add New...** → **Project**.
3. Import your GitHub repository.

### Step 5.2: Configure Monorepo Settings
1. Under **Project Settings**:
   - **Framework Preset:** `Vite`
   - **Root Directory:** Click **Edit** and select `apps/frontend`
   - **Build Command:** `npm run build`
   - **Output Directory:** `dist`
   - **Install Command:** `npm install` (or `npm ci`)

### Step 5.3: Set Environment Variables
Expand **Environment Variables** and add:

| Key | Value | Description |
| :--- | :--- | :--- |
| `VITE_API_URL` | `https://ml-studio-api.onrender.com/api/v1` | URL of your deployed FastAPI backend (with `/api/v1`) |

### Step 5.4: Deploy & Verify SPA Rewrites
1. Click **Deploy**.
2. Vercel will install dependencies, compile the TypeScript code, run Tailwind CSS, and build the distribution assets.
3. Client-side routes (e.g. `/datasets`, `/tournaments`, `/governance`) and security headers are automatically handled by [`apps/frontend/vercel.json`](./apps/frontend/vercel.json).

### Step 5.5: Update Backend CORS
After Vercel assigns your production URL (e.g., `https://ml-studio-frontend.vercel.app`):
1. Go back to your backend compute environment (e.g., Render/Railway).
2. Update `BACKEND_CORS_ORIGINS`:
   ```text
   https://ml-studio-frontend.vercel.app,https://yourcustomdomain.com
   ```
3. Restart or redeploy the backend service to apply the origin changes.

---

## ✅ Part 6: Production Verification Checklist

Perform these sanity checks to ensure all subsystems are functioning seamlessly:

- [ ] **Readiness Probe:** Navigate to `https://<api-domain>/health/ready`. Returns `{"status":"ready","database":"connected"}` confirming the backend connects to Supabase PostgreSQL.
- [ ] **Liveness Probe:** Navigate to `https://<api-domain>/health`. Returns `{"status":"healthy"}`.
- [ ] **Frontend Loading:** Navigate to `https://<vercel-domain>`. Landing page loads with zero console errors.
- [ ] **SPA Direct Linking:** Refresh on `https://<vercel-domain>/login`. Loads without 404 error (handled by `vercel.json` rewrites).
- [ ] **Administrator Authentication:** Log in using the credentials created during bootstrapping. Session JWT cookie is received with `SameSite=None; Secure`.
- [ ] **Two-Factor Authentication (2FA):** Enable TOTP 2FA under account settings to test secret encryption and QR code generation.
- [ ] **Dataset Upload to Supabase S3:** Upload a sample CSV (e.g., `sample_smartphones.csv`). Confirm dataset metadata is stored in Supabase PostgreSQL and raw file is stored in Supabase Storage (`ml-studio-artifacts` bucket).
- [ ] **Model Tournament Execution:** Launch a tournament run. Verify:
  - Worker claims the task from `durable_tasks` table via `FOR UPDATE SKIP LOCKED`.
  - Fold cross-validation executes without data leakage.
  - Model binary weights and HMAC-signed passport manifests are saved into Supabase S3 Storage.
- [ ] **Four-Eyes Governance:** Verify separation-of-duties invariant (`approved_by != created_by`) prevents a model author from unilaterally promoting their own model to production.

---

## 🛠️ Supabase & Vercel Production Gotchas

### 1. Connection Pooler vs Direct Connection
- **Alembic Migrations:** Must run using **Direct Connection (Port 5432)** or **Session Mode (Port 5432)**. Transaction mode (Port 6543) will fail with schema locking and DDL operations.
- **SQLAlchemy with Supavisor:** Supabase uses Supavisor. When using SQLAlchemy with connection pooling, keep `pool_pre_ping=True` (already default in `apps/backend/app/core/database.py`). If connecting via Transaction pooler (Port 6543), ensure prepared statement caching is disabled.

### 2. Cross-Domain Cookies (Vercel + Backend)
When your frontend is on `vercel.app` and backend is on a separate domain (e.g., `onrender.com` or custom domain):
- `COOKIE_SAMESITE` **must be set to `none`**.
- `COOKIE_SECURE` **must be set to `true`**.
- Browsers will drop `SameSite=None` cookies if the request is not sent over HTTPS or if `Secure` is missing.

### 3. Supabase S3 Storage Permissions
- Keep the `ml-studio-artifacts` bucket **private**.
- The backend uses your Supabase S3 Access Key ID & Secret Key to authenticate via the standard AWS S3 API (`boto3`). It does not rely on public bucket URLs, preserving sensitive dataset privacy and model IP.
