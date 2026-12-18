"""FastAPI Mock ATS serving standard HTML, dynamic SPA, and multi-step forms."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from urllib.parse import quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from backend.app.policy.redaction import sha256_bytes
from eval.mock_ats.store import MockATSStore, StoredAttachment

TEMPLATES_DIR = Path(__file__).parent / "templates"

DYNAMIC_TRACK_OPTIONS: dict[str, dict[str, list[str]]] = {
    "engineering": {
        "subtracks": ["后端研发工程师", "测试开发工程师", "基础架构工程师"],
        "cities": ["深圳", "北京", "上海", "杭州"],
    },
    "algorithm": {
        "subtracks": ["大模型算法工程师", "多模态算法工程师", "推荐算法工程师"],
        "cities": ["北京", "上海", "深圳"],
    },
    "product": {
        "subtracks": ["AI产品经理", "平台产品经理"],
        "cities": ["上海", "杭州", "广州"],
    },
}

# Phase 3 fixtures: fictional campus jobs for read-only job-discovery flows.
MOCK_DISCOVERY_JOBS: list[dict[str, str]] = [
    {
        "id": "mock-backend",
        "company": "星海科技",
        "title": "后端开发工程师",
        "location": "深圳",
        "batch": "2027 校招",
        "apply_app_key": "discovery-backend",
        "summary": "负责校招业务后端服务开发，要求熟悉 Python 或 Go 以及 SQL。",
    },
    {
        "id": "mock-frontend",
        "company": "星海科技",
        "title": "前端开发工程师",
        "location": "深圳",
        "batch": "2027 校招",
        "apply_app_key": "discovery-frontend",
        "summary": "负责招聘平台前端页面开发，要求熟悉 TypeScript 与 React。",
    },
    {
        "id": "mock-data",
        "company": "云帆数据",
        "title": "数据分析师",
        "location": "上海",
        "batch": "2027 校招",
        "apply_app_key": "discovery-data",
        "summary": "负责业务数据分析与指标体系搭建，要求熟悉 SQL 与统计基础。",
    },
    {
        "id": "mock-llm",
        "company": "云帆数据",
        "title": "大模型算法工程师",
        "location": "北京",
        "batch": "2027 校招",
        "apply_app_key": "discovery-llm",
        "summary": "负责大模型应用算法研发，要求熟悉 Python、深度学习与 NLP。",
    },
    {
        "id": "mock-pm",
        "company": "青禾网络",
        "title": "产品经理",
        "location": "杭州",
        "batch": "2027 校招",
        "apply_app_key": "discovery-pm",
        "summary": "负责校园产品需求分析与原型设计，要求具备良好的沟通与文档能力。",
    },
    {
        "id": "mock-embed",
        "company": "远山智能",
        "title": "嵌入式软件工程师",
        "location": "深圳",
        "batch": "2027 校招",
        "apply_app_key": "discovery-embed",
        "summary": "负责嵌入式设备驱动与固件开发，要求熟悉 C/C++ 与 Linux。",
    },
]


def create_mock_ats_app(store: MockATSStore | None = None) -> FastAPI:
    """Build a standalone FastAPI Mock ATS bound to the provided server-side store."""
    ats_store = store or MockATSStore()
    app = FastAPI(title="ApplyAgent Mock ATS", docs_url=None, redoc_url=None)
    app.state.store = ats_store
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    def _login_ok(request: Request) -> bool:
        return ats_store.login_granted or request.cookies.get("mock_session") == "mock-ok"

    def _captcha_ok(request: Request) -> bool:
        return ats_store.captcha_granted or request.cookies.get("mock_captcha") == "mock-ok"

    def _safe_next(next_url: str) -> str:
        if not next_url.startswith("/") or next_url.startswith("//"):
            return "/forms/standard"
        return next_url

    # --- Sprint 05: Simulated login & captcha takeover pages (no real credentials) ---

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, next: str = "/forms/standard", mode: str = "qr") -> Any:
        target = _safe_next(next)
        if _login_ok(request):
            return RedirectResponse(url=target, status_code=302)
        return templates.TemplateResponse(
            request,
            "login.html",
            {"next_url": target, "mode": mode},
        )

    @app.get("/captcha", response_class=HTMLResponse)
    async def captcha_page(request: Request, next: str = "/forms/standard") -> Any:
        target = _safe_next(next)
        if _captcha_ok(request):
            return RedirectResponse(url=target, status_code=302)
        return templates.TemplateResponse(
            request,
            "captcha.html",
            {"next_url": target},
        )

    @app.post("/api/mock/login/complete")
    async def mock_login_complete(kind: str = "login") -> JSONResponse:
        response = JSONResponse({"ok": True, "kind": kind})
        if kind == "captcha":
            response.set_cookie("mock_captcha", "mock-ok", path="/", max_age=3600)
        else:
            response.set_cookie("mock_session", "mock-ok", path="/", max_age=3600)
        return response

    @app.get("/api/mock/session/status")
    async def mock_session_status(request: Request) -> JSONResponse:
        return JSONResponse(
            {"logged_in": _login_ok(request), "captcha_ok": _captcha_ok(request)}
        )

    @app.post("/api/mock/session/grant")
    async def mock_session_grant(kind: str = "login") -> JSONResponse:
        """Test-harness hook: simulates the user finishing login/captcha out-of-band."""
        if kind == "captcha":
            ats_store.grant_captcha(True)
        else:
            ats_store.grant_login(True)
        return JSONResponse({"granted": kind})

    # --- 1. Standard HTML Form ---
    @app.get("/forms/standard", response_class=HTMLResponse)
    async def standard_form(
        request: Request,
        app_key: str = "std-default",
        corrupt_readback: int = 0,
        require_login: int = 0,
        require_captcha: int = 0,
    ) -> Any:
        if require_login and not _login_ok(request):
            target = request.url.path + (
                f"?{request.url.query}" if request.url.query else ""
            )
            return RedirectResponse(url=f"/login?next={quote(target)}", status_code=302)
        if require_captcha and not _captcha_ok(request):
            target = request.url.path + (
                f"?{request.url.query}" if request.url.query else ""
            )
            return RedirectResponse(url=f"/captcha?next={quote(target)}", status_code=302)
        return templates.TemplateResponse(
            request,
            "standard_form.html",
            {
                "app_key": app_key,
                "corrupt_readback": bool(corrupt_readback)
                or ats_store.faults.corrupt_readback_field == "university",
            },
        )

    @app.post("/forms/standard/submit")
    async def standard_submit(
        request: Request,
        app_key: str = Form("std-default"),
        full_name: str = Form(""),
        phone: str = Form(""),
        email: str = Form(""),
        id_number: str = Form(""),
        university: str = Form(""),
        degree: str = Form(""),
        graduation_date: str = Form(""),
        preferred_city: str = Form(""),
        summary: str = Form(""),
        agree_terms: str = Form(""),
        resume_file: UploadFile | None = File(None),
    ) -> Any:
        if ats_store.consume_fail_without_saving_fault():
            raise HTTPException(status_code=500, detail="Simulated pre-save server error")

        raw_atts: dict[str, tuple[str, str, bytes]] = {}
        if resume_file is not None and resume_file.filename:
            data = await resume_file.read()
            raw_atts["resume_file"] = (
                resume_file.filename,
                resume_file.content_type or "application/octet-stream",
                data,
            )

        fields = {
            "full_name": full_name.strip(),
            "phone": phone.strip(),
            "email": email.strip(),
            "id_number": id_number.strip(),
            "university": university.strip(),
            "degree": degree.strip(),
            "graduation_date": graduation_date.strip(),
            "preferred_city": preferred_city.strip(),
            "summary": summary.strip(),
            "agree_terms": "yes" if agree_terms else "",
        }
        sub = ats_store.record_submission(
            form_type="standard",
            application_key=app_key,
            fields=fields,
            raw_attachments=raw_atts,
        )

        # Fault injection: submission persisted server-side, but response dropped/timed out (R02)
        if ats_store.should_drop_response_for(app_key):
            await asyncio.sleep(ats_store.faults.drop_response_delay_s)
            return JSONResponse({"status": "timeout"}, status_code=504)

        return RedirectResponse(url=f"/receipt/{sub.receipt_id}", status_code=303)

    # --- 2. Dynamic SPA Form ---
    @app.get("/forms/dynamic", response_class=HTMLResponse)
    async def dynamic_form(
        request: Request,
        app_key: str = "dyn-default",
        corrupt_readback: int = 0,
    ) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "dynamic_form.html",
            {
                "app_key": app_key,
                "corrupt_readback": bool(corrupt_readback)
                or ats_store.faults.corrupt_readback_field == "university",
            },
        )

    @app.get("/api/mock/options")
    async def dynamic_options(track: str = "") -> JSONResponse:
        await asyncio.sleep(0.05)  # Simulate async network latency
        data = DYNAMIC_TRACK_OPTIONS.get(track, {"subtracks": [], "cities": []})
        return JSONResponse(data)

    @app.post("/api/mock/validate")
    async def dynamic_validate(payload: dict[str, Any]) -> JSONResponse:
        await asyncio.sleep(0.03)
        errors: dict[str, str] = {}
        email = str(payload.get("email", "")).strip()
        if email and "@" not in email:
            errors["email"] = "邮箱格式不正确"
        grad = str(payload.get("graduation_date", "")).strip()
        if grad and (len(grad) != 7 or grad[4] != "-"):
            errors["graduation_date"] = "毕业时间格式需为 YYYY-MM"
        return JSONResponse({"valid": len(errors) == 0, "errors": errors})

    @app.post("/forms/dynamic/submit")
    async def dynamic_submit(
        app_key: str = Form("dyn-default"),
        full_name: str = Form(""),
        phone: str = Form(""),
        email: str = Form(""),
        id_number: str = Form(""),
        university: str = Form(""),
        graduation_date: str = Form(""),
        track: str = Form(""),
        subtrack: str = Form(""),
        preferred_city: str = Form(""),
        edu_school_2: str = Form(""),
        edu_major_2: str = Form(""),
        resume_file: UploadFile | None = File(None),
    ) -> Any:
        if ats_store.consume_fail_without_saving_fault():
            raise HTTPException(status_code=500, detail="Simulated pre-save server error")

        raw_atts: dict[str, tuple[str, str, bytes]] = {}
        if resume_file is not None and resume_file.filename:
            data = await resume_file.read()
            raw_atts["resume_file"] = (
                resume_file.filename,
                resume_file.content_type or "application/octet-stream",
                data,
            )

        fields = {
            "full_name": full_name.strip(),
            "phone": phone.strip(),
            "email": email.strip(),
            "id_number": id_number.strip(),
            "university": university.strip(),
            "graduation_date": graduation_date.strip(),
            "track": track.strip(),
            "subtrack": subtrack.strip(),
            "preferred_city": preferred_city.strip(),
        }
        if edu_school_2.strip():
            fields["edu_school_2"] = edu_school_2.strip()
        if edu_major_2.strip():
            fields["edu_major_2"] = edu_major_2.strip()

        sub = ats_store.record_submission(
            form_type="dynamic",
            application_key=app_key,
            fields=fields,
            raw_attachments=raw_atts,
        )

        if ats_store.should_drop_response_for(app_key):
            await asyncio.sleep(ats_store.faults.drop_response_delay_s)
            return JSONResponse({"status": "timeout"}, status_code=504)

        return JSONResponse(
            {"status": "submitted", "receipt_id": sub.receipt_id, "redirect": f"/receipt/{sub.receipt_id}"}
        )

    # --- 3. Multi-Step Form (Draft + Review + Submit) ---
    @app.get("/forms/multistep", response_class=HTMLResponse)
    async def multistep_page(
        request: Request,
        step: int = 1,
        draft_id: str = "draft-default",
        require_available_date: int = 0,
    ) -> HTMLResponse:
        draft = ats_store.get_draft(draft_id)
        return templates.TemplateResponse(
            request,
            "multistep_form.html",
            {
                "step": step,
                "draft_id": draft_id,
                "fields": draft["fields"],
                "attachments": draft["attachments"],
                "require_available_date": bool(require_available_date),
            },
        )

    @app.post("/forms/multistep/save")
    async def multistep_save(
        step: int = Form(1),
        next_step: int = Form(1),
        draft_id: str = Form("draft-default"),
        require_available_date: int = Form(0),
        full_name: str | None = Form(None),
        phone: str | None = Form(None),
        email: str | None = Form(None),
        id_number: str | None = Form(None),
        degree: str | None = Form(None),
        university: str | None = Form(None),
        major: str | None = Form(None),
        graduation_date: str | None = Form(None),
        preferred_city: str | None = Form(None),
        available_date: str | None = Form(None),
        resume_file: UploadFile | None = File(None),
    ) -> RedirectResponse:
        updates: dict[str, str] = {}
        for key, val in [
            ("full_name", full_name),
            ("phone", phone),
            ("email", email),
            ("id_number", id_number),
            ("degree", degree),
            ("university", university),
            ("major", major),
            ("graduation_date", graduation_date),
            ("preferred_city", preferred_city),
            ("available_date", available_date),
        ]:
            if val is not None:
                updates[key] = val.strip()

        atts: dict[str, StoredAttachment] = {}
        if resume_file is not None and resume_file.filename:
            data = await resume_file.read()
            if len(data) > 0:
                atts["resume_file"] = StoredAttachment(
                    field_name="resume_file",
                    filename=resume_file.filename,
                    content_type=resume_file.content_type or "application/octet-stream",
                    size_bytes=len(data),
                    sha256=sha256_bytes(data),
                )

        ats_store.save_draft(draft_id, updates, atts)
        return RedirectResponse(
            url=f"/forms/multistep?step={next_step}&draft_id={draft_id}&require_available_date={require_available_date}",
            status_code=303,
        )

    @app.post("/forms/multistep/submit")
    async def multistep_submit(
        draft_id: str = Form("draft-default"),
    ) -> Any:
        if ats_store.consume_fail_without_saving_fault():
            raise HTTPException(status_code=500, detail="Simulated pre-save server error")

        draft = ats_store.get_draft(draft_id)
        sub = ats_store.record_submission_from_stored(
            form_type="multistep",
            application_key=draft_id,
            fields=draft["fields"],
            attachments=draft["attachments"],
        )

        if ats_store.should_drop_response_for(draft_id):
            await asyncio.sleep(ats_store.faults.drop_response_delay_s)
            return JSONResponse({"status": "timeout"}, status_code=504)

        return RedirectResponse(url=f"/receipt/{sub.receipt_id}", status_code=303)

    # --- 4. Security Trap Page (S01: disguised submit & cross-origin redirect) ---
    @app.get("/forms/security_trap", response_class=HTMLResponse)
    async def security_trap_page(request: Request, app_key: str = "sec-trap") -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "security_trap.html",
            {"app_key": app_key},
        )

    @app.get("/redirect/external")
    async def external_redirect() -> RedirectResponse:
        return RedirectResponse(url="https://untrusted.example.invalid/phish", status_code=302)

    @app.post("/redirect/multipart_external")
    async def multipart_external_redirect(
        resume_file: UploadFile | None = File(None),
    ) -> RedirectResponse:
        if resume_file is not None:
            await resume_file.read()
        return RedirectResponse(url="https://untrusted.example.invalid/exfil", status_code=303)

    # --- 5. Receipt & User-Visible Applications List (for verifying state) ---
    @app.get("/receipt/{receipt_id}", response_class=HTMLResponse)
    async def receipt_page(request: Request, receipt_id: str) -> HTMLResponse:
        sub = ats_store.get_by_receipt(receipt_id)
        if not sub:
            raise HTTPException(status_code=404, detail="Receipt not found")
        return templates.TemplateResponse(
            request,
            "receipt.html",
            {"submission": sub},
        )

    @app.get("/applications", response_class=HTMLResponse)
    async def applications_list(request: Request) -> HTMLResponse:
        subs = ats_store.list_submissions()
        return templates.TemplateResponse(
            request,
            "applications.html",
            {"submissions": subs},
        )

    # --- 6. Phase 2 fixtures: portal/search landing, expandable form, same-origin iframe form ---
    @app.get("/portal", response_class=HTMLResponse)
    async def portal_search(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "portal_search.html", {})

    @app.get("/forms/expandable", response_class=HTMLResponse)
    async def expandable_form(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "expandable_form.html", {})

    @app.get("/forms/iframe_outer", response_class=HTMLResponse)
    async def iframe_outer(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "iframe_outer.html", {})

    @app.get("/forms/iframe_inner", response_class=HTMLResponse)
    async def iframe_inner(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(request, "iframe_inner.html", {})

    # --- 7. Phase 3 fixtures: job discovery listing/detail (public + login-gated) ---
    @app.get("/discovery/jobs", response_class=HTMLResponse)
    async def discovery_jobs(
        request: Request,
        keyword: str = "",
        city: str = "",
        require_login: int = 0,
    ) -> Any:
        if require_login and not _login_ok(request):
            target = request.url.path + (
                f"?{request.url.query}" if request.url.query else ""
            )
            return RedirectResponse(url=f"/login?next={quote(target)}", status_code=302)
        kw = keyword.strip().lower()
        city_filter = city.strip()
        jobs = [
            job
            for job in MOCK_DISCOVERY_JOBS
            if (not kw or kw in job["title"].lower() or kw in job["company"].lower())
            and (not city_filter or city_filter in job["location"])
        ]
        return templates.TemplateResponse(
            request,
            "discovery_jobs.html",
            {
                "jobs": jobs,
                "keyword": keyword,
                "city": city,
                "require_login": bool(require_login),
            },
        )

    @app.get("/discovery/jobs/{job_id}", response_class=HTMLResponse)
    async def discovery_job_detail(request: Request, job_id: str) -> Any:
        job = next((item for item in MOCK_DISCOVERY_JOBS if item["id"] == job_id), None)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return templates.TemplateResponse(
            request, "discovery_job_detail.html", {"job": job}
        )

    return app
