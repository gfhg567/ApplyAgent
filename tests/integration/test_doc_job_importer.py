"""Integration tests for Milestone 2: Feishu/web job-sheet & local Excel/CSV/MD importer."""

from __future__ import annotations

import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.app.api.runtime import AppRuntime
from backend.app.api.server import create_app
from backend.app.config import AppConfig
from backend.app.domain.exceptions import PolicyDeniedError
from backend.app.vault.keyring_store import InMemoryKeyringStore


def _build_minimal_xlsx_with_hyperlinks(path: Path) -> None:
    """Create a valid .xlsx file whose '投递链接' cells use worksheet hyperlink rels."""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""
    shared_strings = """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="10" uniqueCount="10">
  <si><t>公司名称</t></si>
  <si><t>岗位名称</t></si>
  <si><t>城市</t></si>
  <si><t>内推码</t></si>
  <si><t>投递链接</t></si>
  <si><t>星辰AI</t></si>
  <si><t>大模型算法实习生</t></si>
  <si><t>北京</t></si>
  <si><t>STAR2026</t></si>
  <si><t>点击投递</t></si>
</sst>"""
    sheet1 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
           xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheetData>
    <row r="1">
      <c r="A1" t="s"><v>0</v></c>
      <c r="B1" t="s"><v>1</v></c>
      <c r="C1" t="s"><v>2</v></c>
      <c r="D1" t="s"><v>3</v></c>
      <c r="E1" t="s"><v>4</v></c>
    </row>
    <row r="2">
      <c r="A2" t="s"><v>5</v></c>
      <c r="B2" t="s"><v>6</v></c>
      <c r="C2" t="s"><v>7</v></c>
      <c r="D2" t="s"><v>8</v></c>
      <c r="E2" t="s"><v>9</v></c>
    </row>
  </sheetData>
  <hyperlinks>
    <hyperlink ref="E2" r:id="rId1"/>
  </hyperlinks>
</worksheet>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
                Target="https://starai.jobs.feishu.cn/campus/position/739001/detail" TargetMode="External"/>
</Relationships>"""
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("xl/sharedStrings.xml", shared_strings)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/_rels/sheet1.xml.rels", rels)


def test_import_feishu_style_html_job_sheet_with_referral_code_and_incremental_dedup(
    tmp_path: Path,
) -> None:
    """Feishu-style HTML sheet parses jobs + referral codes, normalizes Beisen /custom/xq URLs,
    deduplicates incrementally on second sync, and binds referral_code to LiveValueResolver."""
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )
    html_doc = """<!doctype html><html><body>
      <h2>2026 秋招 AI 岗位汇总表</h2>
      <table>
        <tr><th>公司</th><th>岗位</th><th>工作地点</th><th>批次</th><th>内推码</th><th>网申链接</th></tr>
        <tr>
          <td>三一集团</td>
          <td>Agent 开发工程师</td>
          <td>长沙/北京</td>
          <td>2026秋招</td>
          <td>SANY888</td>
          <td><a href="https://sany.zhiye.com/custom/xq?hideAll=true&amp;jobAdId=1d877a9b-a1ab-4043-9803-7032ec731857">点击投递</a></td>
        </tr>
        <tr>
          <td>字节跳动</td>
          <td>AI Agent 研发工程师</td>
          <td>北京</td>
          <td>2026校招</td>
          <td>BYTE999</td>
          <td><a href="https://jobs.bytedance.com/campus/position/123456/detail">官网投递</a></td>
        </tr>
      </table>
    </body></html>"""

    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=html_doc,
            request=req,
        )
    )

    first = runtime.import_jobs_from_doc_url(
        url="https://example.feishu.cn/wiki/mock-campus-jobs",
        allow_browser_fallback=False,
        transport=transport,
    )
    assert first["status"] == "ok"
    assert first["total_found"] == 2
    assert first["newly_imported"] == 2
    assert first["skipped_existing"] == 0
    assert first["referral_codes_saved"] == 2

    sany_item = next(it for it in first["items"] if it["company_name"] == "三一集团")
    # Beisen /custom/xq URL was normalized cleanly to /form?fromPage=job&jobAdId=...
    assert sany_item["apply_url"] == "https://sany.zhiye.com:443/form?fromPage=job&jobAdId=1d877a9b-a1ab-4043-9803-7032ec731857"
    assert sany_item["referral_code"] == "SANY888"

    # Job-scoped referral_code resolves automatically via LiveValueResolver during autofill!
    runtime.resolver.bind_context(task_id="task-test", job_id=sany_item["job_id"])
    assert runtime.resolver.resolve_field("live:referral_code").value == "SANY888"

    # Incremental sync: running the same Feishu doc again skips already-imported jobs!
    second = runtime.import_jobs_from_doc_url(
        url="https://example.feishu.cn/wiki/mock-campus-jobs",
        allow_browser_fallback=False,
        transport=transport,
    )
    assert second["newly_imported"] == 0
    assert second["skipped_existing"] == 2

    # Keyword + city filter works cleanly
    filtered = runtime.import_jobs_from_doc_url(
        url="https://example.feishu.cn/wiki/mock-campus-jobs",
        keyword="字节",
        city="北京",
        allow_browser_fallback=False,
        transport=transport,
    )
    assert filtered["matched_count"] == 1
    assert filtered["items"][0]["company_name"] == "字节跳动"
    runtime.checkpoints.close()


def test_import_local_xlsx_hyperlinks_csv_markdown_and_security_guards(tmp_path: Path) -> None:
    """Local .xlsx (hyperlink rels), .csv, and .md job sheets import cleanly; disallowed files blocked."""
    runtime = AppRuntime(
        config=AppConfig(app_data_dir=tmp_path / "app-data"),
        keyring_store=InMemoryKeyringStore(),
        allow_explicit_loopback=False,
    )

    # 1. Native .xlsx with cell text "点击投递" and real URL inside hyperlink rels
    xlsx_path = tmp_path / "秋招汇总.xlsx"
    _build_minimal_xlsx_with_hyperlinks(xlsx_path)
    res_xlsx = runtime.import_jobs_from_local_file(file_path=str(xlsx_path))
    assert res_xlsx["status"] == "ok"
    assert res_xlsx["newly_imported"] == 1
    assert res_xlsx["items"][0]["company_name"] == "星辰AI"
    assert res_xlsx["items"][0]["apply_url"] == "https://starai.jobs.feishu.cn:443/campus/position/739001/detail"
    assert res_xlsx["items"][0]["referral_code"] == "STAR2026"

    # 2. CSV file
    csv_path = tmp_path / "jobs.csv"
    csv_path.write_text(
        "公司,岗位,城市,内推码,投递链接\n"
        "智谱AI,大模型应用开发,北京,ZHIPU77,https://zhipu.mokahr.com/campus-recruitment/zhipu/1001#/job/abc\n",
        encoding="utf-8",
    )
    res_csv = runtime.import_jobs_from_local_file(file_path=str(csv_path))
    assert res_csv["status"] == "ok"
    assert res_csv["newly_imported"] == 1
    assert res_csv["items"][0]["referral_code"] == "ZHIPU77"

    # 3. Markdown job sheet (table + bulleted link)
    md_path = tmp_path / "campus.md"
    md_path.write_text(
        "| 公司 | 岗位 | 城市 | 链接 | 内推码 |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| 小米 | AI平台开发 | 北京 | [官网投递](https://xiaomi.jobs.feishu.cn/campus/position/888/detail) | MI666 |\n\n"
        "- 理想汽车 - 自动驾驶算法：https://lixiang.zhiye.com/campus/detail?jobAdId=li-001 内推码：LI2026\n",
        encoding="utf-8",
    )
    res_md = runtime.import_jobs_from_local_file(file_path=str(md_path))
    assert res_md["status"] == "ok"
    assert res_md["newly_imported"] == 2
    assert res_md["referral_codes_saved"] == 2

    # 4. Security: disallowed file extension (.env) is strictly blocked
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text("API_KEY=sk-test", encoding="utf-8")
    with pytest.raises(PolicyDeniedError):
        runtime.import_jobs_from_local_file(file_path=str(secret_file))

    # 5. REST API endpoint verification
    app = create_app(runtime)
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"Authorization": f"Bearer {runtime.session_token}"}
    api_resp = client.post(
        "/api/v1/discovery/import-file",
        json={"file_path": str(md_path)},
        headers=headers,
    )
    assert api_resp.status_code == 200
    body = api_resp.json()
    assert body["status"] == "ok"
    assert body["skipped_existing"] == 2
    runtime.checkpoints.close()
