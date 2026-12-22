"""Universal Job-Sheet & Recruiting Doc Importer (Feishu Doc/Bitable, Web Sheets, Local Excel/CSV/MD).

Read-only parser that extracts structured job postings (company, title, official apply URL,
location, batch, referral code / 内推码) from:
1. Public/shared web job summaries (Feishu Docx/Wiki/Bitable, Tencent Docs, GitHub README,
   Yuque, Notion, HTML tables, Markdown pages).
2. Local job spreadsheets & lists (`.xlsx` including hyperlink rels, `.csv`, `.tsv`, `.md`, `.txt`).

Safety boundaries:
- Only reads public/authorized URLs (no private/loopback hosts unless `allow_loopback=True`).
- Never bypasses login or CAPTCHA gates; returns `status="login_required"` cleanly when a doc
  requires authentication in the visible persistent browser.
- Local file import is strictly restricted to safe text/spreadsheet extensions and bounded size.
- Deduplicates incrementally into `CompanyRegistryService` and saves any extracted `内推码`
  as job-scoped confirmed memory (`referral_code`) for automatic filling during delivery.
"""

from __future__ import annotations

import csv
import io
import re
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from backend.app.browser.channel import BROWSER_STEALTH_ARGS, browser_channel_kwargs
from backend.app.browser.profiles import ensure_profile_dir
from backend.app.config import AppConfig
from backend.app.discovery.collectors import detect_login_gate
from backend.app.discovery.extract import clean_text, is_safe_public_url
from backend.app.domain.exceptions import ApplyAgentError, PolicyDeniedError
from backend.app.domain.models import SensitivityLevel
from backend.app.memory.memory_service import MemoryService
from backend.app.policy.redaction import RedactionGuard
from backend.app.registry.service import CompanyRegistryService

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\)）】，,;；]+", re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]{1,120})\]\((https?://[^\s\)]+)\)")
_REFERRAL_RE = re.compile(
    r"(?:内推码|推荐码|邀请码|内推口令|referral\s*code|invite\s*code)\s*[:：=]?\s*([A-Za-z0-9_-]{4,24})",
    re.IGNORECASE,
)
_REFERRAL_VALUE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,23}$")

_HEADER_PATTERNS: dict[str, tuple[str, ...]] = {
    "company": ("公司", "企业", "招聘单位", "单位名称", "单位", "厂", "company", "employer", "org"),
    "title": ("岗位", "职位", "招聘方向", "方向", "工种", "role", "title", "position", "job"),
    "url": ("投递链接", "网申链接", "内推链接", "官网链接", "报名链接", "校招链接", "投递地址", "链接", "地址", "url", "link", "apply"),
    "location": ("城市", "工作地点", "地点", "坐标", "base", "city", "location"),
    "referral_code": ("内推码", "推荐码", "邀请码", "内推口令", "referral", "invite"),
    "batch": ("批次", "招聘类型", "招聘项目", "届别", "类型", "batch", "category"),
    "deadline": ("截止", "截止时间", "截止日期", "deadline"),
}

_SPA_DOC_HOSTS = (
    "feishu.cn",
    "larkoffice.com",
    "larksuite.com",
    "docs.qq.com",
    "yuque.com",
    "notion.so",
    "notion.site",
    "kdocs.cn",
    "shimo.im",
    "wolai.com",
)

_SKIP_HOST_KEYWORDS = (
    "feishu.cn/wiki",
    "feishu.cn/docx",
    "feishu.cn/base",
    "feishu.cn/sheets",
    "docs.qq.com",
    "w3.org",
    "schema.org",
    "github.com/login",
    "beian.miit.gov.cn",
    "beian.gov.cn",
    "javascript:",
)

_ALLOWED_LOCAL_EXTS = {".xlsx", ".csv", ".tsv", ".md", ".txt", ".html", ".htm"}
_MAX_LOCAL_FILE_BYTES = 20 * 1024 * 1024  # 20 MB


@dataclass(frozen=True)
class ParsedJobItem:
    company_name: str
    title: str
    apply_url: str
    location: str = ""
    batch_name: str = ""
    referral_code: str = ""
    deadline: str = ""


def _trim_url_punctuation(url: str) -> str:
    cleaned = (url or "").strip()
    while cleaned and cleaned[-1] in ".,;:!?)】）】>\"'。，；：！？":
        cleaned = cleaned[:-1]
    return cleaned


def _is_candidate_apply_url(url: str, *, source_url: str = "", allow_loopback: bool = False) -> bool:
    cleaned = _trim_url_punctuation(url)
    if not cleaned or not is_safe_public_url(cleaned, allow_loopback=allow_loopback):
        return False
    low = cleaned.lower()
    if any(low.endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js", ".ico", ".woff", ".woff2")):
        return False
    if source_url and cleaned.rstrip("/") == source_url.rstrip("/"):
        return False
    for skip in _SKIP_HOST_KEYWORDS:
        if skip in low:
            return False
    return True


def _extract_referral_code(text: str) -> str:
    m = _REFERRAL_RE.search(text or "")
    if m:
        return m.group(1).strip()
    return ""


def _infer_company_from_url(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return "待确认企业"
    parts = [p for p in host.split(".") if p and p not in ("www", "jobs", "campus", "join", "hr", "career", "careers", "zhaopin", "app", "m", "com", "cn", "net", "org", "zhiye", "mokahr", "feishu")]
    if parts:
        return parts[0].upper() if len(parts[0]) <= 4 else parts[0].capitalize()
    return host


def _classify_header(cell: str) -> str | None:
    norm = re.sub(r"[\s_\-*（）()【】\[\]:：]", "", (cell or "").strip()).lower()
    if not norm or len(norm) > 20:
        return None
    for role, keywords in _HEADER_PATTERNS.items():
        for kw in keywords:
            if kw in norm:
                return role
    return None


def parse_table_rows(
    rows: list[list[str]],
    *,
    source_url: str = "",
    allow_loopback: bool = False,
) -> list[ParsedJobItem]:
    """Extract jobs from structured tabular rows (Excel, CSV, HTML table, Markdown table)."""
    if not rows:
        return []
    col_map: dict[str, int] = {}
    header_idx = -1
    for idx, row in enumerate(rows[:5]):
        detected: dict[str, int] = {}
        for col_i, cell in enumerate(row):
            role = _classify_header(cell)
            if role and role not in detected:
                detected[role] = col_i
        if len(detected) >= 2 or ("url" in detected and len(detected) >= 1):
            col_map = detected
            header_idx = idx
            break

    data_rows = rows[header_idx + 1 :] if header_idx >= 0 else rows
    items: list[ParsedJobItem] = []
    seen_urls: set[str] = set()

    for row in data_rows:
        if not row or not any(str(c or "").strip() for c in row):
            continue
        cells = [clean_text(str(c or ""), 500) for c in row]
        full_row_text = " ".join(cells)

        def _get(role: str) -> str:
            ci = col_map.get(role)
            if ci is not None and 0 <= ci < len(cells):
                return cells[ci]
            return ""

        # Collect candidate URLs from URL column first, then any cell in the row.
        url_sources = [_get("url")] if "url" in col_map else []
        url_sources.extend(cells)
        found_urls: list[str] = []
        for src in url_sources:
            for m in _URL_RE.finditer(src):
                u = _trim_url_punctuation(m.group(0))
                if _is_candidate_apply_url(u, source_url=source_url, allow_loopback=allow_loopback) and u not in found_urls:
                    found_urls.append(u)
        if not found_urls:
            continue

        company = _get("company")
        title = _get("title")
        location = _get("location")
        batch = _get("batch")
        deadline = _get("deadline")
        ref_raw = _get("referral_code")
        referral_code = ""
        if ref_raw:
            referral_code = _extract_referral_code(ref_raw)
            if not referral_code and _REFERRAL_VALUE_RE.fullmatch(ref_raw.strip()):
                referral_code = ref_raw.strip()
        if not referral_code:
            referral_code = _extract_referral_code(full_row_text)

        # Fallback heuristics when no explicit header row existed
        if not company or not title:
            non_url_cells = [
                c
                for c in cells
                if c
                and not _URL_RE.search(c)
                and c != referral_code
                and c != location
                and c != batch
                and c != deadline
            ]
            if not company and non_url_cells:
                company = non_url_cells[0]
            if not title and len(non_url_cells) >= 2:
                title = non_url_cells[1]

        for u in found_urls:
            if u in seen_urls:
                continue
            seen_urls.add(u)
            comp_final = clean_text(_URL_RE.sub("", company), 120) or _infer_company_from_url(u)
            title_final = clean_text(_URL_RE.sub("", title), 160) or f"{comp_final} 校招/社招岗位"
            items.append(
                ParsedJobItem(
                    company_name=comp_final,
                    title=title_final,
                    apply_url=u,
                    location=clean_text(location, 80),
                    batch_name=clean_text(batch, 60),
                    referral_code=clean_text(referral_code, 32),
                    deadline=clean_text(deadline, 40),
                )
            )
    return items


class _HtmlTableAndLinkParser(HTMLParser):
    """Extract HTML tables (preserving hrefs inside cells) plus standalone anchors."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base_url = base_url
        self.tables: list[list[list[str]]] = []
        self._cur_table: list[list[str]] | None = None
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None
        self._cur_href: str | None = None
        self._anchor_buf: list[str] = []
        self.anchors: list[tuple[str, str, str]] = []  # (text, href, context_line)
        self._line_buf: list[str] = []
        self.text_lines: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "table":
            self._cur_table = []
        elif t == "tr" and self._cur_table is not None:
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._cur_cell = []
        elif t == "a":
            href = (attr_map.get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                abs_href = urljoin(self._base_url, href) if self._base_url else href
                self._cur_href = abs_href
                self._anchor_buf = []
                if self._cur_cell is not None:
                    self._cur_cell.append(f" {abs_href} ")
        elif t in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr"):
            self._flush_line()

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t == "a" and self._cur_href is not None:
            anchor_text = clean_text(" ".join(self._anchor_buf), 160)
            ctx = clean_text(" ".join(self._line_buf), 300)
            self.anchors.append((anchor_text, self._cur_href, ctx))
            self._line_buf.append(f" {self._cur_href} ")
            self._cur_href = None
            self._anchor_buf = []
        elif t in ("td", "th") and self._cur_cell is not None and self._cur_row is not None:
            self._cur_row.append(clean_text(" ".join(self._cur_cell), 500))
            self._cur_cell = None
        elif t == "tr" and self._cur_row is not None and self._cur_table is not None:
            if any(self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._cur_table is not None:
            if self._cur_table:
                self.tables.append(self._cur_table)
            self._cur_table = None
        elif t in ("p", "div", "li", "h1", "h2", "h3", "h4"):
            self._flush_line()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0 or not data:
            return
        if self._cur_cell is not None:
            self._cur_cell.append(data)
        if self._cur_href is not None:
            self._anchor_buf.append(data)
        self._line_buf.append(data)

    def _flush_line(self) -> None:
        line = clean_text(" ".join(self._line_buf), 600)
        if line:
            self.text_lines.append(line)
        self._line_buf = []


def parse_text_or_markdown(
    text: str,
    *,
    source_url: str = "",
    allow_loopback: bool = False,
) -> list[ParsedJobItem]:
    """Parse Markdown tables, Markdown links, or plain text job summary lines."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    items: list[ParsedJobItem] = []
    seen_urls: set[str] = set()

    # 1. Markdown pipe tables
    table_buf: list[list[str]] = []

    def _flush_md_table() -> None:
        nonlocal table_buf
        if len(table_buf) >= 2:
            for item in parse_table_rows(table_buf, source_url=source_url, allow_loopback=allow_loopback):
                if item.apply_url not in seen_urls:
                    seen_urls.add(item.apply_url)
                    items.append(item)
        table_buf = []

    for ln in lines:
        if ln.startswith("|") and ln.count("|") >= 2:
            cells = [c.strip() for c in ln.strip("|").split("|")]
            # Skip separator rows like | --- | --- |
            if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
                continue
            # Expand markdown links inside table cells so URLs are visible to parse_table_rows
            expanded = [
                _MD_LINK_RE.sub(lambda m: f"{m.group(1)} {m.group(2)}", c) for c in cells
            ]
            table_buf.append(expanded)
        else:
            _flush_md_table()
    _flush_md_table()

    # 2. Line-by-line / paragraph scanning for URLs, Markdown links, and referral codes
    for idx, ln in enumerate(lines):
        # Gather small surrounding context (current line + previous line if no URL on prev)
        prev_ln = lines[idx - 1] if idx > 0 and not _URL_RE.search(lines[idx - 1]) else ""
        next_ln = lines[idx + 1] if idx + 1 < len(lines) and not _URL_RE.search(lines[idx + 1]) else ""
        context = f"{prev_ln} {ln} {next_ln}"
        ref_code = _extract_referral_code(ln) or _extract_referral_code(context)

        # Markdown links first
        for m in _MD_LINK_RE.finditer(ln):
            label = clean_text(m.group(1), 160)
            url = _trim_url_punctuation(m.group(2))
            if url in seen_urls or not _is_candidate_apply_url(url, source_url=source_url, allow_loopback=allow_loopback):
                continue
            seen_urls.add(url)
            prefix = clean_text(_MD_LINK_RE.sub("", ln), 160)
            comp, title = _split_company_and_title(prefix or prev_ln, label, url)
            items.append(
                ParsedJobItem(
                    company_name=comp,
                    title=title,
                    apply_url=url,
                    referral_code=ref_code,
                )
            )

        # Bare URLs on the line
        for m in _URL_RE.finditer(ln):
            url = _trim_url_punctuation(m.group(0))
            if url in seen_urls or not _is_candidate_apply_url(url, source_url=source_url, allow_loopback=allow_loopback):
                continue
            seen_urls.add(url)
            without_url = clean_text(_URL_RE.sub("", ln), 180)
            without_url = _REFERRAL_RE.sub("", without_url).strip(" -|：:·•*")
            comp, title = _split_company_and_title(without_url or prev_ln, "", url)
            items.append(
                ParsedJobItem(
                    company_name=comp,
                    title=title,
                    apply_url=url,
                    referral_code=ref_code,
                )
            )
    return items


def _split_company_and_title(line_text: str, anchor_label: str, url: str) -> tuple[str, str]:
    generic_labels = {"投递", "投递链接", "网申链接", "点击投递", "立即投递", "官网", "链接", "校招", "内推链接", "查看详情"}
    clean_line = re.sub(r"^[\d一二三四五六七八九十]+[\.、\)\）]\s*", "", (line_text or "").strip())
    clean_line = _REFERRAL_RE.sub("", clean_line).strip(" -|：:·•*[]【】")
    clean_anchor = (anchor_label or "").strip()
    if clean_anchor in generic_labels:
        clean_anchor = ""

    combined = clean_line or clean_anchor
    if combined:
        parts = re.split(r"\s*[-—–|/｜：:]\s*", combined, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return clean_text(parts[0], 100), clean_text(parts[1], 160)
        if clean_line and clean_anchor and clean_anchor not in clean_line:
            return clean_text(clean_line, 100), clean_text(clean_anchor, 160)
        return clean_text(combined, 100), f"{clean_text(combined, 60)} 校招/社招岗位"
    comp = _infer_company_from_url(url)
    return comp, f"{comp} 校招/社招岗位"


def parse_html_job_sheet(
    html: str,
    *,
    base_url: str = "",
    allow_loopback: bool = False,
) -> list[ParsedJobItem]:
    """Extract jobs from HTML tables, anchor lists, and text lines."""
    parser = _HtmlTableAndLinkParser(base_url=base_url)
    parser.feed(html or "")
    parser.close()
    parser._flush_line()

    items: list[ParsedJobItem] = []
    seen_urls: set[str] = set()

    for tbl in parser.tables:
        for item in parse_table_rows(tbl, source_url=base_url, allow_loopback=allow_loopback):
            if item.apply_url not in seen_urls:
                seen_urls.add(item.apply_url)
                items.append(item)

    for text_item in parse_text_or_markdown(
        "\n".join(parser.text_lines), source_url=base_url, allow_loopback=allow_loopback
    ):
        if text_item.apply_url not in seen_urls:
            seen_urls.add(text_item.apply_url)
            items.append(text_item)

    for anchor_text, href, ctx in parser.anchors:
        u = _trim_url_punctuation(href)
        if u in seen_urls or not _is_candidate_apply_url(u, source_url=base_url, allow_loopback=allow_loopback):
            continue
        seen_urls.add(u)
        comp, title = _split_company_and_title(ctx, anchor_text, u)
        items.append(
            ParsedJobItem(
                company_name=comp,
                title=title,
                apply_url=u,
                referral_code=_extract_referral_code(ctx),
            )
        )
    return items


# --- Zero-dependency native XLSX reader (supports sharedStrings + hyperlink rels!) ---

_CELL_COL_RE = re.compile(r"^([A-Z]+)")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def read_xlsx_rows(path: Path) -> list[list[str]]:
    """Read rows from all worksheets of an .xlsx file, appending embedded cell hyperlinks."""
    all_rows: list[list[str]] = []
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    parts = [
                        (t.text or "")
                        for t in si.iter()
                        if t.tag.endswith("}t") or t.tag == "t"
                    ]
                    shared_strings.append("".join(parts))

        sheet_files = sorted(
            n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)
        )
        for sheet_name in sheet_files:
            # Load hyperlink relationship targets for this sheet (xl/worksheets/_rels/sheetN.xml.rels)
            rels_name = sheet_name.replace("xl/worksheets/", "xl/worksheets/_rels/") + ".rels"
            rel_targets: dict[str, str] = {}
            if rels_name in names:
                try:
                    rels_root = ET.fromstring(zf.read(rels_name))
                    for rel in rels_root:
                        rid = rel.attrib.get("Id") or ""
                        target = rel.attrib.get("Target") or ""
                        if rid and target:
                            rel_targets[rid] = target
                except ET.ParseError:
                    pass

            sheet_root = ET.fromstring(zf.read(sheet_name))
            # Map cell ref (e.g. "C2") -> hyperlink URL
            cell_hyperlinks: dict[str, str] = {}
            for hl in sheet_root.iter():
                if hl.tag.endswith("}hyperlink") or hl.tag == "hyperlink":
                    ref = hl.attrib.get("ref") or ""
                    # r:id namespace varies; find any attribute ending with 'id'
                    rid = next(
                        (v for k, v in hl.attrib.items() if k.endswith("}id") or k == "r:id"),
                        "",
                    )
                    target = rel_targets.get(rid, "")
                    if ref and target.startswith(("http://", "https://")):
                        cell_hyperlinks[ref.split(":")[0].upper()] = target

            for row_el in sheet_root.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_cells: dict[int, str] = {}
                max_col = -1
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    cell_ref = (c_el.attrib.get("r") or "").upper()
                    m_col = _CELL_COL_RE.match(cell_ref)
                    col_i = _col_letters_to_index(m_col.group(1)) if m_col else (max_col + 1)
                    max_col = max(max_col, col_i)
                    c_type = c_el.attrib.get("t") or ""
                    val = ""
                    if c_type == "inlineStr":
                        parts = [
                            (t.text or "")
                            for t in c_el.iter()
                            if t.tag.endswith("}t") or t.tag == "t"
                        ]
                        val = "".join(parts)
                    else:
                        v_el = next(
                            (ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"),
                            None,
                        )
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if c_type == "s" and raw_v.isdigit():
                            si_idx = int(raw_v)
                            val = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                        else:
                            val = raw_v
                    hl_url = cell_hyperlinks.get(cell_ref)
                    if hl_url and hl_url not in val:
                        val = f"{val} {hl_url}".strip()
                    row_cells[col_i] = val
                if max_col >= 0:
                    all_rows.append([row_cells.get(i, "") for i in range(max_col + 1)])
    return all_rows


def parse_local_jobs_file(
    file_path: str | Path,
    *,
    allow_loopback: bool = False,
) -> list[ParsedJobItem]:
    """Read a local Excel (.xlsx), CSV, TSV, Markdown, HTML, or TXT job list safely."""
    path = Path(file_path).expanduser().resolve()
    if not path.exists() or not path.is_file():
        raise ApplyAgentError(
            code="RESOURCE_NOT_FOUND",
            safe_message=f"未找到本地文件：{path.name}",
            retryable=False,
        )
    ext = path.suffix.lower()
    if ext not in _ALLOWED_LOCAL_EXTS:
        raise PolicyDeniedError(
            f"仅支持导入以下格式的岗位文件：{', '.join(sorted(_ALLOWED_LOCAL_EXTS))}",
            code="INVALID_INPUT",
        )
    size = path.stat().st_size
    if size > _MAX_LOCAL_FILE_BYTES:
        raise ApplyAgentError(
            code="INVALID_INPUT",
            safe_message="岗位文件超过 20MB 限制",
            retryable=False,
        )
    if ext == ".xlsx":
        rows = read_xlsx_rows(path)
        return parse_table_rows(rows, allow_loopback=allow_loopback)

    raw_bytes = path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        text = raw_bytes.decode("utf-8", errors="replace")

    if ext in (".csv", ".tsv"):
        delim = "\t" if ext == ".tsv" else ","
        reader = csv.reader(io.StringIO(text), delimiter=delim)
        rows = [list(r) for r in reader]
        return parse_table_rows(rows, allow_loopback=allow_loopback)
    if ext in (".html", ".htm"):
        return parse_html_job_sheet(text, allow_loopback=allow_loopback)
    return parse_text_or_markdown(text, allow_loopback=allow_loopback)


def _rewrite_github_blob_to_raw(url: str) -> str:
    parsed = urlsplit(url)
    if (parsed.hostname or "").lower() == "github.com" and "/blob/" in parsed.path:
        raw_path = parsed.path.replace("/blob/", "/", 1)
        return f"https://raw.githubusercontent.com{raw_path}"
    return url


def _is_spa_doc_url(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == d or host.endswith(f".{d}") for d in _SPA_DOC_HOSTS)


_DOM_EXTRACT_DOC_JS = r"""
() => {
  const rows = [];
  const anchors = [];
  const lines = [];
  const seenHref = new Set();

  // 1. Standard tables + Feishu Bitable / Sheet grid rows ([role="row"])
  const rowNodes = document.querySelectorAll('tr, [role="row"]');
  for (const r of Array.from(rowNodes)) {
    const cells = Array.from(r.querySelectorAll('th, td, [role="gridcell"], [role="columnheader"], .cell'));
    if (cells.length >= 2) {
      const out = cells.map(c => {
        const txt = (c.innerText || c.textContent || '').replace(/\s+/g, ' ').trim();
        const links = Array.from(c.querySelectorAll('a[href]')).map(a => a.href).filter(Boolean);
        return links.length ? (txt + ' ' + links.join(' ')).trim() : txt;
      });
      if (out.some(Boolean)) rows.push(out);
    }
  }

  // 2. Visible anchors with surrounding row/block text
  for (const a of Array.from(document.querySelectorAll('a[href]'))) {
    const href = a.href || '';
    if (!href.startsWith('http')) continue;
    const text = (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim();
    const box = a.closest('tr, [role="row"], li, p, .docx-text-block, .ace-line, div');
    const ctx = box ? (box.innerText || box.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 320) : text;
    const key = href + '|' + text.slice(0, 40);
    if (!seenHref.has(key)) {
      seenHref.add(key);
      anchors.push({ text, href, ctx });
    }
  }

  // 3. Body text lines (catches plain text URLs inside Feishu Docx / Bitable cells)
  const bodyText = (document.body && document.body.innerText) ? document.body.innerText : '';
  for (const ln of bodyText.split(/\r?\n/)) {
    const cleaned = ln.replace(/\s+/g, ' ').trim();
    if (cleaned) lines.push(cleaned.slice(0, 500));
  }
  return {
    title: document.title || '',
    url: location.href || '',
    rows: rows.slice(0, 800),
    anchors: anchors.slice(0, 800),
    lines: lines.slice(0, 1500),
  };
}
"""


def _collect_doc_via_browser(
    url: str,
    *,
    config: AppConfig,
    allow_loopback: bool = False,
    max_scrolls: int = 8,
) -> tuple[str, str, list[ParsedJobItem]]:
    """Read-only Playwright extractor for JS-rendered Feishu Docx / Bitable / Tencent Docs.

    Uses the persistent `job-discovery` profile so the user's manual login is reused.
    Never logs in or bypasses auth; returns status='login_required' if gated.
    """
    from playwright.sync_api import sync_playwright

    profile_dir = ensure_profile_dir(config.browser_profiles_dir, config.discovery_profile_name)
    launch_kwargs: dict[str, Any] = {
        "headless": config.discovery_browser_headless,
        "args": list(BROWSER_STEALTH_ARGS),
        **browser_channel_kwargs(config.browser_channel),
    }
    collected_rows: list[list[str]] = []
    collected_anchors: list[tuple[str, str, str]] = []
    collected_lines: list[str] = []
    seen_row_sigs: set[str] = set()
    seen_anchor_sigs: set[str] = set()
    seen_line_sigs: set[str] = set()
    final_url = url
    html_head = ""

    with sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(str(profile_dir), **launch_kwargs)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            page.wait_for_timeout(2000)
            final_url = page.url or url
            try:
                html_head = page.content()[:200_000]
            except Exception:
                html_head = ""
            gate = detect_login_gate(final_url, html_head)
            if gate == "login":
                return (
                    "login_required",
                    "该文档需要登录飞书/文档账号才能读取：请在打开的浏览器窗口中登录一次后重试。",
                    [],
                )
            if gate == "captcha":
                return (
                    "captcha_required",
                    "该文档触发了安全验证：请在可见浏览器完成验证后重试。",
                    [],
                )

            # Incrementally scroll to harvest virtualized Feishu Bitable / long Docx content
            for step in range(max_scrolls):
                snap = page.evaluate(_DOM_EXTRACT_DOC_JS)
                if isinstance(snap, dict):
                    for r in snap.get("rows") or []:
                        sig = "|".join(str(x) for x in r)
                        if sig and sig not in seen_row_sigs:
                            seen_row_sigs.add(sig)
                            collected_rows.append([str(x) for x in r])
                    for a in snap.get("anchors") or []:
                        if isinstance(a, dict):
                            sig = f"{a.get('href')}|{a.get('text')}"
                            if sig not in seen_anchor_sigs:
                                seen_anchor_sigs.add(sig)
                                collected_anchors.append(
                                    (str(a.get("text") or ""), str(a.get("href") or ""), str(a.get("ctx") or ""))
                                )
                    for ln in snap.get("lines") or []:
                        s = str(ln)
                        if s not in seen_line_sigs:
                            seen_line_sigs.add(s)
                            collected_lines.append(s)
                if step + 1 < max_scrolls:
                    moved = page.evaluate(
                        """() => {
                          const scrollers = [document.scrollingElement, ...document.querySelectorAll('.bitable-grid-scroll, .docx-scroll-container, [class*="scroll"]')];
                          let anyMoved = false;
                          for (const el of scrollers) {
                            if (!el || el.scrollHeight <= el.clientHeight + 40) continue;
                            const before = el.scrollTop;
                            el.scrollTop = Math.min(el.scrollHeight, before + Math.max(600, el.clientHeight * 0.85));
                            if (el.scrollTop > before + 5) anyMoved = true;
                          }
                          return anyMoved;
                        }"""
                    )
                    if not moved:
                        break
                    page.wait_for_timeout(450)
        finally:
            context.close()

    items: list[ParsedJobItem] = []
    seen_urls: set[str] = set()
    for it in parse_table_rows(collected_rows, source_url=final_url, allow_loopback=allow_loopback):
        if it.apply_url not in seen_urls:
            seen_urls.add(it.apply_url)
            items.append(it)
    for it in parse_text_or_markdown(
        "\n".join(collected_lines), source_url=final_url, allow_loopback=allow_loopback
    ):
        if it.apply_url not in seen_urls:
            seen_urls.add(it.apply_url)
            items.append(it)
    for anchor_text, href, ctx in collected_anchors:
        u = _trim_url_punctuation(href)
        if u in seen_urls or not _is_candidate_apply_url(u, source_url=final_url, allow_loopback=allow_loopback):
            continue
        seen_urls.add(u)
        comp, title = _split_company_and_title(ctx, anchor_text, u)
        items.append(
            ParsedJobItem(
                company_name=comp,
                title=title,
                apply_url=u,
                referral_code=_extract_referral_code(ctx),
            )
        )
    if items:
        return "ok", f"已通过浏览器解析到 {len(items)} 条岗位链接", items
    return "empty", "文档中未找到可识别的外部投递链接（如为加密/权限文档，请确认已登录并具有查看权限）", []


def parse_job_doc_url(
    url: str,
    *,
    config: AppConfig,
    allow_loopback: bool = False,
    allow_browser_fallback: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> tuple[str, str, list[ParsedJobItem]]:
    """Fetch and parse jobs from a Feishu Doc/Bitable, GitHub README, or any web recruiting sheet."""
    cleaned_url = (url or "").strip()
    if not is_safe_public_url(cleaned_url, allow_loopback=allow_loopback):
        raise PolicyDeniedError(
            "仅支持公开的 http/https 岗位汇总链接",
            code="INVALID_URL",
        )
    fetch_url = _rewrite_github_blob_to_raw(cleaned_url)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,text/plain,text/markdown,application/json;q=0.9,*/*;q=0.5",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
    }
    items: list[ParsedJobItem] = []
    http_gate = "none"
    http_err = ""
    try:
        with httpx.Client(
            timeout=max(10.0, config.discovery_http_timeout_seconds),
            follow_redirects=True,
            headers=headers,
            trust_env=False,
            transport=transport,
        ) as client:
            resp = client.get(fetch_url)
            final_url = str(resp.url)
            if not is_safe_public_url(final_url, allow_loopback=allow_loopback):
                raise PolicyDeniedError("文档重定向到了不允许访问的地址", code="INVALID_URL")
            if resp.status_code < 400:
                body = resp.text[:3_000_000]
                http_gate = detect_login_gate(final_url, body)
                ctype = (resp.headers.get("content-type") or "").lower()
                if "html" in ctype or "<table" in body[:5000].lower() or "<a " in body[:5000].lower():
                    items = parse_html_job_sheet(body, base_url=final_url, allow_loopback=allow_loopback)
                else:
                    items = parse_text_or_markdown(body, source_url=final_url, allow_loopback=allow_loopback)
            else:
                http_err = f"HTTP {resp.status_code}"
    except PolicyDeniedError:
        raise
    except Exception as exc:
        http_err = str(exc)[:100]

    if items:
        return "ok", f"已从岗位汇总页解析到 {len(items)} 条投递链接", items

    # Fall back to read-only persistent Playwright browser for JS-rendered Feishu / Tencent Docs
    if allow_browser_fallback and (_is_spa_doc_url(cleaned_url) or http_gate in ("login", "none")):
        try:
            return _collect_doc_via_browser(
                cleaned_url, config=config, allow_loopback=allow_loopback
            )
        except Exception:
            pass

    if http_gate == "login":
        return "login_required", "该文档需要登录后查看，请在浏览器中登录该文档平台后重试。", []
    if http_err:
        return "error", f"读取岗位汇总链接失败（{http_err}）", []
    return "empty", "页面中未解析到有效的外部投递链接", []


def import_parsed_jobs(
    items: list[ParsedJobItem],
    *,
    registry: CompanyRegistryService,
    memory: MemoryService | None,
    redaction: RedactionGuard,
    source_tag: str,
    keyword: str = "",
    city: str = "",
    limit: int = 100,
    allow_loopback: bool = False,
) -> dict[str, Any]:
    """Filter, deduplicate, and incrementally import parsed jobs + bind referral codes into memory."""
    kw = (keyword or "").strip().lower()
    ct = (city or "").strip().lower()
    lim = max(1, min(300, int(limit)))

    matched: list[ParsedJobItem] = []
    for it in items:
        blob = f"{it.company_name} {it.title} {it.location} {it.batch_name}".lower()
        if kw and kw not in blob:
            continue
        if ct and ct not in (it.location or "").lower() and ct not in blob:
            continue
        matched.append(it)
        if len(matched) >= lim:
            break

    newly_imported = 0
    skipped_existing = 0
    referral_codes_saved = 0
    imported_cards: list[dict[str, Any]] = []

    for it in matched:
        try:
            res = registry.import_job(
                company_name=redaction.sanitize_text(it.company_name)[:120] or "企业待确认",
                title=redaction.sanitize_text(it.title)[:160] or "校招/社招岗位",
                apply_url=it.apply_url,
                location=redaction.sanitize_text(it.location)[:80] or None,
                batch_name=redaction.sanitize_text(it.batch_name)[:60] or None,
                source=source_tag,
                allow_loopback=allow_loopback,
            )
        except (ApplyAgentError, PolicyDeniedError):
            continue
        if res.is_existing_job:
            skipped_existing += 1
        else:
            newly_imported += 1
        if it.referral_code and memory is not None:
            try:
                memory.write_memory(
                    mem_key="referral_code",
                    kind="preference",
                    value=redaction.sanitize_text(it.referral_code)[:32],
                    scope_type="job_scope",
                    scope_id=res.job.id,
                    source_ref=source_tag,
                    sensitivity=SensitivityLevel.PUBLIC,
                    confirm=True,
                    allow_overwrite=True,
                )
                referral_codes_saved += 1
            except Exception:
                pass
        imported_cards.append(
            {
                "job_id": res.job.id,
                "company_name": res.job.company_name,
                "title": res.job.title,
                "location": res.job.location or "",
                "batch_name": res.job.batch_name or "",
                "apply_url": res.job.apply_url,
                "referral_code": it.referral_code,
                "is_new": not res.is_existing_job,
            }
        )

    return {
        "total_found": len(items),
        "matched_count": len(matched),
        "newly_imported": newly_imported,
        "skipped_existing": skipped_existing,
        "referral_codes_saved": referral_codes_saved,
        "items": imported_cards,
    }
