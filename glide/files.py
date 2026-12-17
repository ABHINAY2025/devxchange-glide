"""Direct file access for the agent: find, read and write files without driving an editor
through the screen. Building a web page from a resume becomes: find the resume, read it,
write the HTML, open it in the browser. That's seconds instead of minutes of scrolling,
zooming and typing.

Scope: any local folder. Credential stores and app data (.ssh, .aws, AppData ...) and secret-looking
files are off limits, nothing is written into Windows or program folders, and nothing executable
is written."""

import datetime
import os
import re

HOME = os.path.expanduser("~")
MAX_READ_CHARS = 60_000
MAX_WRITE_CHARS = 400_000

SKIP_DIRS = {"node_modules", "__pycache__", "venv", ".venv", "env", "site-packages", "dist", "build",
             "$recycle.bin", "appdata", "windows", "program files", "program files (x86)"}
SECRET_NAMES = re.compile(r"(^\.env)|(\.(pem|key|pfx|p12|kdbx|ovpn|ppk)$)|(^id_(rsa|ed25519|ecdsa))|"
                          r"(credential)|(secret)|(password)|(\.git-credentials)|(token)", re.I)
NO_WRITE_EXT = {".exe", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".wsf", ".wsh", ".scr", ".msi",
                ".msp", ".reg", ".lnk", ".url", ".hta", ".com", ".pif", ".dll", ".sys", ".cpl", ".inf", ".jse"}
TEXT_EXT = {".txt", ".md", ".markdown", ".html", ".htm", ".css", ".js", ".ts", ".tsx", ".jsx", ".json", ".csv",
            ".tsv", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".toml", ".py", ".java", ".c", ".cpp", ".h", ".cs",
            ".go", ".rs", ".rb", ".php", ".sql", ".sh", ".log", ".svg", ".tex", ".rtf", ".srt", ".vtt"}


CREDENTIAL_DIRS = {".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", "appdata", ".config"}
SYSTEM_DIRS = ("c:\\windows", "c:\\program files", "c:\\program files (x86)", "c:\\programdata")


def _check_path(path: str, must_exist=False, writing=False) -> str:
    p = os.path.expandvars(os.path.expanduser(path.strip().strip('"')))
    if not os.path.isabs(p):
        p = os.path.join(known_folders().get("Desktop", HOME), p)
    p = os.path.realpath(p)
    parts = [x.lower() for x in p.split(os.sep)]
    if CREDENTIAL_DIRS & set(parts):
        raise ValueError("that folder holds app data or credentials; it's off limits")
    if writing:
        low = p.lower()
        if any(low == d or low.startswith(d + "\\") for d in SYSTEM_DIRS):
            raise ValueError("won't write into Windows or program folders")
    if SECRET_NAMES.search(os.path.basename(p)):
        raise ValueError("that looks like a file with secrets; ask the user to open it themselves")
    if must_exist and not os.path.exists(p):
        raise ValueError(f"{p} doesn't exist")
    return p


_folders = None


def known_folders():
    global _folders
    if _folders is None:
        from .agent import _known_folders  # SHGetKnownFolderPath lookup lives there
        _folders = _known_folders()
    return _folders


def find_files(query: str, folder: str = "", limit: int = 20) -> str:
    """Files whose name contains every word of the query, newest first."""
    words = [w.lower() for w in re.split(r"[\s*]+", query) if w]
    if not words:
        raise ValueError("find_files needs a query")
    roots = [_check_path(folder, must_exist=True)] if folder else \
        list(dict.fromkeys(known_folders().values())) + [os.path.join(HOME, "OneDrive")]
    hits, scanned = [], 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        base_depth = root.rstrip(os.sep).count(os.sep)
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if not x.startswith(".") and x.lower() not in SKIP_DIRS]
            if d.count(os.sep) - base_depth >= 4:
                dirs[:] = []
            for f in files + [x for x in dirs]:
                scanned += 1
                name = f.lower()
                if all(w in name for w in words) and not SECRET_NAMES.search(f):
                    full = os.path.join(d, f)
                    try:
                        hits.append((os.path.getmtime(full), full, os.path.isdir(full)))
                    except OSError:
                        pass
            if scanned > 60_000:
                break
    seen, out = set(), []
    for mtime, full, is_dir in sorted(hits, reverse=True):
        if full in seen:
            continue
        seen.add(full)
        when = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
        out.append(f"{full}{os.sep if is_dir else ''}  (modified {when})")
        if len(out) >= limit:
            break
    return "\n".join(out) if out else f"No files or folders named like {query!r} in the user's folders."


def read_file(path: str) -> str:
    p = _check_path(path, must_exist=True)
    if os.path.isdir(p):
        entries = sorted(os.listdir(p))[:200]
        return f"{p} is a folder containing:\n" + "\n".join(entries)
    ext = os.path.splitext(p)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(p)
        text = "\n\n".join((page.extract_text() or "") for page in reader.pages[:60])
        if len(text.strip()) < 40:
            return f"{p}: this PDF has no text layer (it's scanned images). Open it on screen to read it."
    elif ext == ".docx":
        import docx
        d = docx.Document(p)
        text = "\n".join(par.text for par in d.paragraphs)
        for t in d.tables:
            for row in t.rows:
                text += "\n" + " | ".join(c.text for c in row.cells)
    elif ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        chunks = []
        for ws in wb.worksheets[:5]:
            chunks.append(f"## Sheet {ws.title}")
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i >= 500:
                    chunks.append("…")
                    break
                chunks.append(",".join("" if v is None else str(v) for v in row))
        text = "\n".join(chunks)
    elif ext == ".pptx":
        import pptx
        prs = pptx.Presentation(p)
        text = "\n\n".join(f"## Slide {i + 1}\n" + "\n".join(sh.text_frame.text for sh in s.shapes if sh.has_text_frame)
                           for i, s in enumerate(prs.slides))
    elif ext in TEXT_EXT or ext == "":
        with open(p, "rb") as f:
            raw = f.read(MAX_READ_CHARS * 4)
        if b"\x00" in raw[:4096]:
            return f"{p} is a binary file; open it in its app instead."
        text = raw.decode("utf-8", errors="replace")
    else:
        return f"{p}: can't read {ext} files as text. Open it on screen with open_app instead."
    if len(text) > MAX_READ_CHARS:
        text = text[:MAX_READ_CHARS] + "\n… (truncated; the file has more)"
    return f"Contents of {p}:\n\n{text}"


def write_file(path: str, content: str, overwrite: bool = False) -> str:
    p = _check_path(path, writing=True)
    ext = os.path.splitext(p)[1].lower()
    if ext in NO_WRITE_EXT:
        raise ValueError(f"won't create {ext} files (they can run programs)")
    if len(content) > MAX_WRITE_CHARS:
        raise ValueError("that's too much for one file")
    if os.path.isdir(p):
        raise ValueError(f"{p} is a folder")
    if os.path.exists(p) and not overwrite:
        raise ValueError(f"{p} already exists. Choose a new name, or announce the change and pass overwrite true.")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return f"Saved {p} ({len(content):,} characters)."
