<div align="center">

<!-- Replace the placeholder below with a screenshot or demo GIF of the app. -->

# Drive-Pool

### Your Google Drive accounts. One clean workspace.

[![Python](https://img.shields.io/badge/Python-3.10+-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Google Drive](https://img.shields.io/badge/Google%20Drive-4285F4?style=for-the-badge&logo=googledrive&logoColor=white)](https://developers.google.com/drive)
[![License](https://img.shields.io/badge/License-Not%20Specified-lightgrey?style=for-the-badge)](#license)

**Create a Drive-Pool account, connect your Google Drives, and browse, search, upload, monitor, and share** from one beautiful FastAPI workspace.

[Getting Started](#-quick-start) · [Features](#-features) · [Configuration](#-configuration) · [Security](#-security) · [Contributing](#-contributing)

</div>

---

> [!IMPORTANT]
> **Drive-Pool does not merge Google Drive accounts or increase their quotas.**
> Each account keeps its own storage and permissions. Drive-Pool provides a unified view and management experience for accounts you own.

## Why Drive-Pool?

Managing several Google accounts usually means switching tabs, losing context, and repeating the same uploads. Drive-Pool brings those accounts into one focused dashboard:

```text
Google Account A ─┐
                  ├──► Drive-Pool Dashboard
Google Account B ─┤     ├─ Combined quota overview
                  │     ├─ Account-specific file browser
Google Account C ─┘     ├─ Targeted uploads
                        └─ Link-sharing controls
```

## ✨ Features

| Feature | What it does |
| :--- | :--- |
| **Platform accounts** | Register and sign in to a Drive-Pool account |
| **Multi-account dashboard** | Connect several Google accounts and view them side by side |
| **Storage overview** | Compare used and available storage with individual per-drive usage trackers |
| **Global search** | Search file names and indexed content across connected drives |
| **Folder browser** | Navigate folders, files, and nested locations in each account |
| **Account-aware uploads** | Choose the destination account and folder for every upload |
| **Link sharing** | Set Viewer, Commenter, or Editor access—or remove link access |
| **Shared link copy** | Quickly copy a generated shared-file link from the browser |
| **Encrypted credentials** | Encrypt saved OAuth tokens and OAuth state in a local SQLite database |
| **Reconnect support** | Refresh permissions for existing Google accounts |

## 🖼️ Screenshots

The app currently uses an account overview and a dedicated file-browser page:

- **Storage dashboard** — combined quota summary and connected accounts
- **Drive browser** — breadcrumbs, uploads, file details, pagination, and sharing controls

> Screenshots are coming soon. Add them to this section as `docs/screenshots/dashboard.png` and `docs/screenshots/browser.png` for an even more visual README.

## 🧰 Tech Stack

| Area | Technology |
| :--- | :--- |
| Web framework | FastAPI |
| ASGI server | Uvicorn |
| HTML templates | Jinja2 |
| Google integration | Google Drive API, OAuth 2.0 |
| Credentials | Cryptography / Fernet |
| Local storage | SQLite |
| Configuration | python-dotenv |
| Tests | pytest |

## 🚀 Quick Start

### Prerequisites

- Windows, macOS, or Linux
- Python **3.10 or newer**
- A Google account
- A Google Cloud project with the **Google Drive API** enabled

### 1. Clone the repository

```bash
git clone https://github.com/AdityaSharma2457/drive-pool.git
cd drive-pool
```

### 2. Create a virtual environment

<details open>
<summary><strong>Windows (PowerShell)</strong></summary>

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

</details>

<details>
<summary><strong>macOS / Linux</strong></summary>

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

</details>

### 3. Configure Google OAuth

1. Open [Google Cloud Console](https://console.cloud.google.com/).
2. Create or select a project.
3. Enable the **Google Drive API**.
4. Configure the OAuth consent screen.
5. Create an OAuth 2.0 client for a **Web application**.
6. Add this authorized redirect URI:

   ```text
   http://localhost:8000/auth/google/callback
   ```

7. Download the client credentials JSON and save it in the project root as:

   ```text
   credentials.json
   ```

### 4. Generate an encryption key

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Use the first value for token encryption and the second for session signing. Create a `.env` file in the project root:

```dotenv
TOKEN_ENCRYPTION_KEY=your-generated-fernet-key
SESSION_SECRET_KEY=your-generated-session-secret
GOOGLE_CLIENT_SECRETS_FILE=credentials.json
GOOGLE_REDIRECT_URI=http://localhost:8000/auth/google/callback
DATABASE_PATH=data/drivepool.sqlite3
```

> [!WARNING]
> Keep both secrets private and unchanged. Losing or changing `TOKEN_ENCRYPTION_KEY` will make previously stored credentials unreadable.

### 5. Start Drive-Pool

```bash
uvicorn app.main:app --reload
```

Open **[http://localhost:8000](http://localhost:8000)**, create a Drive-Pool account, and then connect a Google account.

The health endpoint is available at **[http://localhost:8000/health](http://localhost:8000/health)**.

## ⚙️ Configuration

| Setting | Required | Default | Purpose |
| :--- | :---: | :--- | :--- |
| `TOKEN_ENCRYPTION_KEY` | Yes | — | Fernet key for encrypted credentials and OAuth state |
| `SESSION_SECRET_KEY` | Recommended | `TOKEN_ENCRYPTION_KEY` | Signs the platform's session cookie |
| `GOOGLE_CLIENT_SECRETS_FILE` | No | `credentials.json` | Google OAuth client JSON |
| `GOOGLE_REDIRECT_URI` | No | `http://localhost:8000/auth/google/callback` | OAuth callback URL |
| `DATABASE_PATH` | No | `data/drivepool.sqlite3` | Local SQLite database location |
| `APP_HTTPS` | No | `false` | Set to `true` behind HTTPS so session cookies are marked secure |

Environment variables in `.env` are loaded from the project root.

## 🗂️ Project Structure

```text
drive-pool/
├── app/
│   ├── main.py          # FastAPI routes and Google Drive integration
│   ├── storage.py       # Quota calculations
│   ├── store.py         # Encrypted SQLite storage
│   ├── static/
│   │   └── style.css
│   └── templates/
│       ├── index.html   # Account dashboard
│       └── drive.html   # File browser
├── tests/
│   ├── test_app.py
│   └── test_storage.py
├── .gitignore
├── requirements.txt
└── README.md
```

## 🧪 Testing

Run the complete test suite:

```bash
pytest
```

Run it with verbose output:

```bash
pytest -v
```

## 🔐 Security

- OAuth tokens are encrypted at rest with a Fernet key controlled by the operator.
- OAuth state uses a hash and is encrypted in SQLite.
- Drive-Pool requests broad `drive` access because Google does not offer a permissions-only scope for sharing arbitrary existing files.
- Only connect accounts you own and trust this application with.
- Link sharing can expose a file to anyone who has the link. Review the role carefully before saving:

  | Role | Access |
  | :--- | :--- |
  | Viewer | Read-only |
  | Commenter | View and comment |
  | Editor | Modify the file |
  | Remove | Turn off public link access |

> [!CAUTION]
> Never commit `credentials.json`, `.env`, the SQLite database, or the encryption key.

## 🚧 Local Use vs. Production

Drive-Pool is designed as a **single-operator local application**. The current implementation does not provide:

- public multi-user authentication
- tenant-separated account storage
- CSRF protection
- HTTPS termination
- secrets management
- rate limiting
- a managed production database

Do not expose this starter publicly on the internet without adding those controls.

Google's OAuth verification and restricted-scope review process may apply before a public app can request broad Drive access.

## ⚠️ Known Limitations

- Google keeps quotas and permissions separate for every account.
- Drive-Pool is a Drive browser and upload tool, not a storage backend or S3-compatible API.
- Google Drive API limits and account-specific upload limits still apply.
- Revoked or expired OAuth credentials require reconnecting the account.
- Some organization policies prevent external link sharing or editing permissions.
- Use of Google Drive APIs must remain within [Google's Terms of Service](https://developers.google.com/terms).

## 🤝 Contributing

Contributions are welcome.

1. Fork the repository.
2. Create a descriptive branch:
   ```bash
   git checkout -b feature/your-feature-name
   ```
3. Make your changes and add focused tests.
4. Run `pytest`.
5. Open a pull request.

Please keep credentials, OAuth tokens, databases, and personal account data out of commits.

## License

No license has been specified yet. A license can be added as `LICENSE` to clarify how the project may be used and redistributed.

---

<div align="center">

**Built for a simpler multi-account Google Drive workflow.**

If Drive-Pool helps you, consider leaving a ⭐ on GitHub.

</div>
