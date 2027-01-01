import os
import logging
import json
import re
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, quote_plus, urlencode, urlparse
from workers import asgi
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseUpload

from app.storage import DriveUsage, summarize_storage
from app.store import (
    authenticate_user,
    consume_oauth_state_details,
    create_user,
    delete_account,
    get_credentials,
    get_user,
    initialize_database,
    list_accounts,
    save_oauth_state,
    save_account,
)

ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)
load_dotenv(ROOT / ".env")
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(ROOT / "data" / "drivepool.sqlite3")))
CLIENT_SECRETS_PATH = Path(
    os.getenv("GOOGLE_CLIENT_SECRETS_FILE", str(ROOT / "credentials.json"))
)
REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI", "http://localhost:8000/auth/google/callback"
)
redirect_parts = urlparse(REDIRECT_URI)
if redirect_parts.scheme == "http" and redirect_parts.hostname in {
    "localhost",
    "127.0.0.1",
    "::1",
}:
    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
SCOPES = [
    "https://www.googleapis.com/auth/drive",
]
SHARING_SCOPE = SCOPES[0]


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database(DATABASE_PATH)
    yield


app = FastAPI(title="Drive-Pool", lifespan=lifespan)
Default = asgi.entrypoint(app)
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("SESSION_SECRET_KEY") or os.getenv("TOKEN_ENCRYPTION_KEY") or "local-development-change-me",
    https_only=os.getenv("APP_HTTPS", "false").lower() == "true",
    same_site="lax",
)
app.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "app" / "templates")


def _current_user(request: Request) -> dict | None:
    user_id = request.session.get("user_id")
    if not user_id:
        return None
    return get_user(DATABASE_PATH, int(user_id))


def _require_user(request: Request) -> dict:
    user = _current_user(request)
    if not user:
        raise HTTPException(status_code=303, headers={"Location": "/login"})
    return user


def _read_drive_usage(account: dict[str, str], user_id: int) -> DriveUsage:
    credentials_info = get_credentials(DATABASE_PATH, account["email"], user_id)
    credentials = Credentials.from_authorized_user_info(credentials_info, SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(GoogleRequest())
        save_account(DATABASE_PATH, account["email"], credentials.to_json(), user_id)

    service = build("drive", "v3", credentials=credentials, cache_discovery=False)
    about = service.about().get(
        fields="user(displayName,emailAddress),storageQuota(limit,usage)"
    ).execute()
    quota = about.get("storageQuota", {})
    user = about.get("user", {})
    return DriveUsage(
        email=user.get("emailAddress", account["email"]),
        display_name=user.get("displayName"),
        used_bytes=int(quota["usage"]) if quota.get("usage") is not None else None,
        limit_bytes=int(quota["limit"]) if quota.get("limit") is not None else None,
    )


def _drive_service(email: str, user_id: int):
    credentials_info = get_credentials(DATABASE_PATH, email, user_id)
    credentials = Credentials.from_authorized_user_info(credentials_info, SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(GoogleRequest())
        save_account(DATABASE_PATH, email, credentials.to_json(), user_id)
    return build("drive", "v3", credentials=credentials, cache_discovery=False)


def _account_has_scope(email: str, required_scope: str, user_id: int) -> bool:
    credentials_info = get_credentials(DATABASE_PATH, email, user_id)
    scopes = credentials_info.get("scopes", [])
    if isinstance(scopes, str):
        scopes = scopes.split()
    return required_scope in scopes


def _sharing_error_notice(error: HttpError) -> str:
    try:
        payload = json.loads(error.content.decode("utf-8"))
        details = payload.get("error", {}).get("errors", [])
        reason = details[0].get("reason") if details else None
    except (AttributeError, IndexError, TypeError, ValueError):
        reason = None

    messages = {
        "insufficientFilePermissions": "This account cannot change sharing for this file. Ask its owner for sharing access.",
        "domainPolicy": "The file owner's organization blocks link sharing outside its domain.",
        "cannotModifyInheritedTeamDrivePermission": "This file inherits sharing from its shared drive; change access on the shared-drive folder instead.",
        "sharingRateLimitExceeded": "Google temporarily limited sharing changes. Try again later.",
    }
    if reason in messages:
        return messages[reason]
    if isinstance(reason, str) and re.fullmatch(r"[A-Za-z0-9_-]+", reason):
        return f"Google denied this sharing change ({reason})."
    return f"Google denied this sharing change (HTTP {error.resp.status})."


def _validate_folder_id(folder_id: str | None) -> None:
    if folder_id and not re.fullmatch(r"[A-Za-z0-9_-]+", folder_id):
        raise HTTPException(status_code=400, detail="Invalid Drive folder ID")


def _drive_path(email: str, folder_id: str | None = None) -> str:
    url = f"/accounts/{quote(email, safe='@.')}/files"
    if folder_id:
        url += "?" + urlencode({"folder_id": folder_id})
    return url


def _drive_redirect(
    email: str,
    folder_id: str | None,
    notice: str,
    shared_link: str | None = None,
) -> RedirectResponse:
    url = _drive_path(email, folder_id)
    params = {"notice": notice}
    if shared_link:
        params["shared_link"] = shared_link
    separator = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{separator}{urlencode(params)}", 303)


def _format_bytes(value: int | None) -> str:
    if value is None:
        return "Not reported"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    amount = float(value)
    for unit in units:
        if amount < 1000 or unit == units[-1]:
            return f"{amount:.1f} {unit}" if unit != "B" else f"{int(amount)} B"
        amount /= 1000
    return "Not reported"


def _token_exchange_notice(error: Exception) -> str:
    code = getattr(error, "error", None)
    if isinstance(code, str) and code.isascii() and code.replace("_", "").isalnum():
        if code == "invalid_client":
            return "Google rejected the OAuth client (invalid_client); refresh credentials.json from Google Cloud"
        if code == "invalid_grant":
            return "Google rejected the authorization code (invalid_grant); start a fresh connection"
        return f"Google OAuth token exchange failed ({code})"
    return f"OAuth token exchange failed ({type(error).__name__}); restart the connection"


def _fetch_google_token(flow, authorization_response: str) -> None:
    previous_setting = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
    try:
        flow.fetch_token(authorization_response=authorization_response)
    finally:
        if previous_setting is None:
            os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
        else:
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = previous_setting


@app.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    if _current_user(request):
        return RedirectResponse("/", 303)
    return templates.TemplateResponse(
        request=request,
        name="auth.html",
        context={"mode": "register", "error": request.query_params.get("error")},
    )


@app.post("/register")
def register(request: Request, name: str = Form(...), email: str = Form(...), password: str = Form(...)):
    try:
        user = create_user(DATABASE_PATH, name, email, password)
    except ValueError as error:
        return RedirectResponse(f"/register?error={quote_plus(str(error))}", 303)
    if user is None:
        return RedirectResponse("/register?error=An+account+with+this+email+already+exists", 303)
    request.session["user_id"] = user["id"]
    return RedirectResponse("/", 303)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if _current_user(request):
        return RedirectResponse("/", 303)
    return templates.TemplateResponse(
        request=request,
        name="auth.html",
        context={"mode": "login", "error": request.query_params.get("error")},
    )


@app.post("/login")
def login(request: Request, email: str = Form(...), password: str = Form(...)):
    user = authenticate_user(DATABASE_PATH, email, password)
    if user is None:
        return RedirectResponse("/login?error=Invalid+email+or+password", 303)
    request.session["user_id"] = user["id"]
    request.session["user_name"] = user["name"]
    return RedirectResponse("/", 303)


@app.post("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", 303)


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request):
    user = _require_user(request)
    accounts = list_accounts(DATABASE_PATH, user["id"])
    drives = []
    for account in accounts:
        try:
            drives.append(_read_drive_usage(account, user["id"]))
        except Exception as error:
            detail = "Reconnect this account to refresh its quota."
            if isinstance(error, HttpError) and error.resp.status == 403:
                detail = "Drive metadata access was denied. Reconnect and grant access."
            drives.append(DriveUsage(email=account["email"], error=detail))

    summary = summarize_storage(drives)
    colors = ("#8bd2af", "#c5e17d", "#8cb9ed", "#f2ae83", "#c5a4ec", "#63c6c2")
    storage_breakdown = []
    for index, drive in enumerate(drives):
        used_percent = None
        if drive.used_bytes is not None and drive.limit_bytes:
            used_percent = min(drive.used_bytes / drive.limit_bytes * 100, 100)
        storage_breakdown.append(
            {
                "email": drive.email,
                "label": drive.display_name or drive.email,
                "used_bytes": drive.used_bytes,
                "limit_bytes": drive.limit_bytes,
                "available_bytes": drive.available_bytes,
                "used_percent": used_percent,
                "color": colors[index % len(colors)],
                "error": drive.error,
            }
        )
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "user": user,
            "accounts": drives,
            "summary": summary,
            "storage_breakdown": storage_breakdown,
            "format_bytes": _format_bytes,
            "client_configured": CLIENT_SECRETS_PATH.is_file(),
            "notice": request.query_params.get("notice"),
        },
    )


@app.get("/auth/google")
def google_login(request: Request, login_hint: str | None = None):
    user = _require_user(request)
    if not CLIENT_SECRETS_PATH.is_file():
        return RedirectResponse("/?notice=Add+Google+OAuth+credentials+to+connect+an+account", 303)
    if not os.getenv("TOKEN_ENCRYPTION_KEY"):
        return RedirectResponse("/?notice=Set+TOKEN_ENCRYPTION_KEY+before+connecting+accounts", 303)

    flow = Flow.from_client_secrets_file(
        str(CLIENT_SECRETS_PATH), scopes=SCOPES, redirect_uri=REDIRECT_URI
    )
    authorization_url, state = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="consent select_account",
        login_hint=login_hint,
    )
    save_oauth_state(DATABASE_PATH, state, flow.code_verifier, user["id"])
    return RedirectResponse(authorization_url, 303)


@app.get("/auth/google/callback")
def google_callback(request: Request):
    state = request.query_params.get("state")
    if not state:
        return RedirectResponse("/?notice=Google+sign-in+state+did+not+match", 303)
    if request.query_params.get("error"):
        return RedirectResponse("/?notice=Google+account+connection+was+cancelled", 303)
    oauth_details = consume_oauth_state_details(DATABASE_PATH, state)
    if not oauth_details:
        return RedirectResponse("/?notice=OAuth+state+expired+or+already+used;+start+again", 303)
    code_verifier, oauth_user_id = oauth_details
    if oauth_user_id is None:
        return RedirectResponse("/login?error=Sign+in+before+connecting+Google+Drive", 303)
    platform_user = get_user(DATABASE_PATH, oauth_user_id)
    if not platform_user:
        return RedirectResponse("/login?error=Your+account+is+no+longer+available", 303)
    signed_in_user = _current_user(request)
    if signed_in_user and signed_in_user["id"] != platform_user["id"]:
        return RedirectResponse("/?notice=Google+account+connection+did+not+match+your+session", 303)
    request.session["user_id"] = platform_user["id"]
    request.session["user_name"] = platform_user["name"]

    stage = "token exchange"
    try:
        flow = Flow.from_client_secrets_file(
            str(CLIENT_SECRETS_PATH),
            scopes=SCOPES,
            state=state,
            redirect_uri=REDIRECT_URI,
            code_verifier=code_verifier,
        )
        _fetch_google_token(flow, str(request.url))
        credentials = flow.credentials
        stage = "Google Drive permission check"
        granted_scopes = set(credentials.scopes or [])
        if not set(SCOPES).issubset(granted_scopes):
            raise ValueError("Google did not grant all requested Drive scopes")
        stage = "Google Drive account lookup"
        service = build("drive", "v3", credentials=credentials, cache_discovery=False)
        google_profile = service.about().get(fields="user(emailAddress)").execute().get("user", {})
        email = google_profile.get("emailAddress")
        if not email:
            raise ValueError("Google did not return an account email")
        stage = "encrypted token storage"
        save_account(DATABASE_PATH, email, credentials.to_json(), platform_user["id"])
    except Exception as error:
        oauth_error_code = getattr(error, "error", None)
        logger.error(
            "Google OAuth callback failed during %s (%s, code=%s)",
            stage,
            type(error).__name__,
            oauth_error_code if isinstance(oauth_error_code, str) else "unavailable",
        )
        if stage == "token exchange":
            notice = _token_exchange_notice(error)
        elif stage == "Google Drive account lookup" and isinstance(error, HttpError):
            if error.resp.status == 403:
                notice = "Google Drive API returned 403; enable the API and check OAuth access"
            elif error.resp.status == 401:
                notice = "Google rejected Drive access; reconnect and grant the requested access"
            else:
                notice = f"Google Drive account lookup failed (HTTP {error.resp.status})"
        elif stage == "Google Drive account lookup":
            notice = "Could not read the Google account profile; verify Drive API setup"
        elif stage == "Google Drive permission check":
            notice = "Google did not grant browse and upload access; reconnect and approve all requested permissions"
        else:
            notice = "Could not securely save the account; check TOKEN_ENCRYPTION_KEY"
        return RedirectResponse(f"/?notice={quote_plus(notice)}", 303)
    return RedirectResponse("/?notice=Google+Drive+account+connected", 303)


@app.get("/accounts/{email}/files", response_class=HTMLResponse)
def browse_drive(
    request: Request,
    email: str,
    folder_id: str | None = None,
    page_token: str | None = None,
):
    user = _require_user(request)
    if email not in {account["email"] for account in list_accounts(DATABASE_PATH, user["id"])}:
        return RedirectResponse("/?notice=Connect+this+Google+account+first", 303)
    _validate_folder_id(folder_id)
    try:
        service = _drive_service(email, user["id"])
        current_folder = None
        parent_folder_id = None
        if folder_id:
            current_folder = service.files().get(
                fileId=folder_id, fields="id,name,mimeType,parents"
            ).execute()
            if current_folder.get("mimeType") != "application/vnd.google-apps.folder":
                raise HTTPException(status_code=400, detail="Selected item is not a folder")
            parents = current_folder.get("parents", [])
            parent_folder_id = parents[0] if parents and parents[0] != "root" else None

        query = f"'{folder_id or 'root'}' in parents and trashed = false"
        result = service.files().list(
            q=query,
            pageSize=100,
            pageToken=page_token,
            orderBy="folder,name",
            fields="nextPageToken,files(id,name,mimeType,size,modifiedTime,webViewLink,permissions(id,type,role))",
        ).execute()
    except HTTPException:
        raise
    except HttpError as error:
        if error.resp.status == 403:
            detail = "Google denied Drive listing. Reconnect this account and grant the new Drive access."
        elif error.resp.status == 404:
            detail = "That folder is unavailable or was deleted."
        else:
            detail = f"Could not load Drive contents (HTTP {error.resp.status})."
        return templates.TemplateResponse(
            request=request,
            name="drive.html",
            context={"email": email, "error": detail, "files": []},
            status_code=403 if error.resp.status == 403 else 502,
        )
    except Exception:
        return templates.TemplateResponse(
            request=request,
            name="drive.html",
            context={
                "user": user,
                "email": email,
                "error": "Could not load this Drive. Reconnect the account and try again.",
                "files": [],
            },
            status_code=502,
        )

    files = result.get("files", [])
    for drive_file in files:
        drive_file["is_folder"] = drive_file.get("mimeType") == "application/vnd.google-apps.folder"
        drive_file["link_permission"] = next(
            (
                permission
                for permission in drive_file.get("permissions", [])
                if permission.get("type") == "anyone"
            ),
            None,
        )
    next_page_url = None
    if result.get("nextPageToken"):
        query_params = {"page_token": result["nextPageToken"]}
        if folder_id:
            query_params["folder_id"] = folder_id
        next_page_url = (
            f"/accounts/{quote(email, safe='@.')}/files?{urlencode(query_params)}"
        )
    return templates.TemplateResponse(
        request=request,
        name="drive.html",
        context={
            "email": email,
            "files": files,
            "folder": current_folder,
            "folder_id": folder_id or "",
            "parent_folder_id": parent_folder_id,
            "next_page_url": next_page_url,
            "notice": request.query_params.get("notice"),
            "shared_link": request.query_params.get("shared_link"),
            "has_sharing_scope": _account_has_scope(email, SHARING_SCOPE, user["id"]),
            "format_bytes": _format_bytes,
        },
    )


@app.post("/accounts/{email}/upload")
def upload_to_drive(
    request: Request,
    email: str,
    file: UploadFile = File(...),
    folder_id: str = Form(""),
):
    user = _require_user(request)
    if email not in {account["email"] for account in list_accounts(DATABASE_PATH, user["id"])}:
        return RedirectResponse("/?notice=Connect+this+Google+account+first", 303)
    folder_id = folder_id or None
    _validate_folder_id(folder_id)
    if not file.filename:
        return RedirectResponse(_drive_path(email, folder_id), 303)

    try:
        service = _drive_service(email, user["id"])
        body = {"name": Path(file.filename).name}
        if folder_id:
            body["parents"] = [folder_id]
        media = MediaIoBaseUpload(
            file.file,
            mimetype=file.content_type or "application/octet-stream",
            resumable=True,
        )
        service.files().create(
            body=body, media_body=media, fields="id,name"
        ).execute()
    except HttpError as error:
        if error.resp.status == 403:
            notice = "Upload denied. Reconnect this account and grant file creation access."
        else:
            notice = f"Upload failed (Google Drive HTTP {error.resp.status})."
        return _drive_redirect(email, folder_id, notice)
    except Exception:
        notice = "Upload failed. Reconnect the account and try again."
        return _drive_redirect(email, folder_id, notice)
    return _drive_redirect(email, folder_id, "File uploaded to Google Drive")


@app.post("/accounts/{email}/files/{file_id}/share")
def set_file_link_access(
    request: Request,
    email: str,
    file_id: str,
    role: str = Form(...),
    folder_id: str = Form(""),
):
    user = _require_user(request)
    if email not in {account["email"] for account in list_accounts(DATABASE_PATH, user["id"])}:
        return RedirectResponse("/?notice=Connect+this+Google+account+first", 303)
    _validate_folder_id(folder_id or None)
    if not re.fullmatch(r"[A-Za-z0-9_-]+", file_id):
        raise HTTPException(status_code=400, detail="Invalid Drive file ID")
    if role not in {"reader", "commenter", "writer", "none"}:
        raise HTTPException(status_code=400, detail="Unsupported link access role")
    try:
        if not _account_has_scope(email, SHARING_SCOPE, user["id"]):
            return _drive_redirect(
                email,
                folder_id or None,
                "Reconnect this Google account and approve full Drive access before changing sharing",
            )
    except (KeyError, ValueError):
        return _drive_redirect(email, folder_id or None, "Reconnect this Google account before sharing files")

    try:
        service = _drive_service(email, user["id"])
        file_resource = service.files().get(
            fileId=file_id,
            fields="id,webViewLink,permissions(id,type,role),capabilities(canShare)",
            supportsAllDrives=True,
        ).execute()
        if not file_resource.get("capabilities", {}).get("canShare", True):
            return _drive_redirect(
                email,
                folder_id or None,
                "This account cannot change sharing for this file. Ask its owner for sharing access.",
            )
        link_permission = next(
            (
                permission
                for permission in file_resource.get("permissions", [])
                if permission.get("type") == "anyone"
            ),
            None,
        )

        if role == "none":
            if link_permission:
                service.permissions().delete(
                    fileId=file_id,
                    permissionId=link_permission["id"],
                    supportsAllDrives=True,
                ).execute()
            return _drive_redirect(email, folder_id or None, "Link access removed")

        permission_body = {
            "type": "anyone",
            "role": role,
            "allowFileDiscovery": False,
        }
        if link_permission:
            service.permissions().update(
                fileId=file_id,
                permissionId=link_permission["id"],
                body={"role": role},
                fields="id,type,role",
                supportsAllDrives=True,
            ).execute()
        else:
            service.permissions().create(
                fileId=file_id,
                body=permission_body,
                fields="id,type,role",
                supportsAllDrives=True,
            ).execute()
    except HttpError as error:
        if error.resp.status == 404:
            notice = "That file is unavailable or was deleted"
        elif error.resp.status == 403:
            notice = _sharing_error_notice(error)
        else:
            notice = f"Could not update link access (Google Drive HTTP {error.resp.status})"
        return _drive_redirect(email, folder_id or None, notice)
    except Exception:
        return _drive_redirect(email, folder_id or None, "Could not update link access; reconnect and try again")

    if role == "writer":
        access_label = "Editor"
    else:
        access_label = {"reader": "Viewer", "commenter": "Commenter"}[role]
    link = file_resource.get("webViewLink") or f"https://drive.google.com/open?id={file_id}"
    return _drive_redirect(
        email,
        folder_id or None,
        f"Anyone with the link can now access this file as {access_label}",
        link,
    )


@app.post("/accounts/{email}/disconnect")
def disconnect_account(request: Request, email: str):
    user = _require_user(request)
    delete_account(DATABASE_PATH, email, user["id"])
    return RedirectResponse("/?notice=Google+Drive+account+disconnected", 303)


@app.get("/search", response_class=HTMLResponse)
def search_files(request: Request, q: str = ""):
    user = _require_user(request)
    query = q.strip()
    results = []
    errors = []
    if query:
        escaped_query = query.replace("\\", "\\\\").replace("'", "\\'")
        for account in list_accounts(DATABASE_PATH, user["id"]):
            try:
                service = _drive_service(account["email"], user["id"])
                response = service.files().list(
                    q=f"fullText contains '{escaped_query}' and trashed=false",
                    pageSize=25,
                    spaces="drive",
                    orderBy="modifiedTime desc",
                    fields="files(id,name,mimeType,size,modifiedTime,webViewLink)",
                ).execute()
                for drive_file in response.get("files", []):
                    drive_file["account_email"] = account["email"]
                    drive_file["is_folder"] = drive_file.get("mimeType") == "application/vnd.google-apps.folder"
                    results.append(drive_file)
            except Exception as error:
                logger.error("Drive search failed for %s: %s", account["email"], type(error).__name__)
                errors.append(account["email"])
    return templates.TemplateResponse(
        request=request,
        name="search.html",
        context={
            "user": user,
            "query": query,
            "results": results,
            "errors": errors,
            "format_bytes": _format_bytes,
        },
    )


@app.get("/health")
def health():
    return {"status": "ok"}
