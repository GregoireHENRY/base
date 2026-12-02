"""Presentations shown in Files as PDF pages (a deck there was only "too large" to show before). No browser shows
a PowerPoint file, so the hub's computer turns one into a PDF: with LibreOffice when it has it, else with PowerPoint on
Windows, driven from PowerShell through its COM interface (nothing more to install). The PDF is kept in the state
folder, by the file's computer, path, size and time. The file comes from its computer as a download does, through
that node's checks."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from ..config import state_dir

PRESENTATION = (".pptx", ".ppt", ".pptm", ".pps", ".ppsx", ".odp")
MAX = 300 * 2**20  # larger: downloaded, not converted
KEEP = 40  # PDFs kept, the least recently shown going first
TIMEOUT = 300  # seconds for one conversion

lock = asyncio.Lock()  # one conversion at a time: there is one PowerPoint for all
log = logging.getLogger("base.hub")

# PowerPoint opens the copy read-only, without a window and with macros off (AutomationSecurity 3), and saves it as
# a PDF (32: ppSaveAsPDF). A file it refuses as is, it opens again repairing it (Open2007's OpenAndRepair), as its
# dialog would offer. A PowerPoint already running (someone at work in it) is used as it is and left running; one started
# for this is closed again, unless a presentation was opened in it meanwhile. What went wrong is said on one line,
# the call and PowerPoint's own words (the first failure on a real deck said only "COMException").
POWERSHELL = r"""
param([string]$Src, [string]$Dst)
$ErrorActionPreference = 'Stop'
$was = [bool](Get-Process POWERPNT -ErrorAction SilentlyContinue)
$app = $null; $deck = $null; $failed = $null; $first = ''
try {
  $app = New-Object -ComObject PowerPoint.Application
  $app.AutomationSecurity = 3
  try { $deck = $app.Presentations.Open($Src, -1, 0, 0) }
  catch { $first = $_.Exception.Message; $deck = $app.Presentations.Open2007($Src, -1, 0, 0, -1) }
  $deck.SaveAs($Dst, 32)
  if ($first) { Write-Output 'repaired' }
} catch {
  $failed = $_.Exception
} finally {
  try { if ($deck) { $deck.Close() } } catch {}
  try { if ($app -and -not $was -and $app.Presentations.Count -eq 0) { $app.Quit() } } catch {}
  if ($app) { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($app) }
}
if ($failed) {
  $e = $failed; while ($e.InnerException) { $e = $e.InnerException }
  $said = '{0} (0x{1:X8})' -f $failed.Message, $e.HResult
  if ($first) { $said = "$first; repairing it: $said" }
  Write-Output ($said -replace '\s+', ' ')
  exit 1
}
"""


def folder() -> Path:
    d = state_dir() / "previews"
    d.mkdir(parents=True, exist_ok=True)
    return d


def key(node: str, root: str, path: str, size: int, version: str) -> str:
    return hashlib.sha256("\0".join((node, root, path, str(size), version)).encode()).hexdigest()[:32]


def soffice() -> str | None:
    for c in (shutil.which("soffice"), r"C:\Program Files\LibreOffice\program\soffice.exe",
              "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if c and Path(c).is_file():
            return c
    return None


def powerpoint() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"PowerPoint.Application\CLSID").Close()
        return True
    except OSError:
        return False


def converter() -> str | None:
    """What turns a presentation into a PDF on this computer, if anything does."""
    return "LibreOffice" if soffice() else "PowerPoint" if powerpoint() else None


async def convert(src: Path, out: Path) -> bool:
    """The presentation src made into the PDF out; RuntimeError saying why not. True when PowerPoint had to repair
    it first: its pages may then lack something (a repaired deck cut short came out with its first slides only)."""
    office = soffice()
    who = "LibreOffice" if office else "PowerPoint"
    with tempfile.TemporaryDirectory(dir=folder()) as tmp:
        if office:
            made = Path(tmp) / (src.stem + ".pdf")
            cmd = [office, "--headless", "--norestore", f"-env:UserInstallation={Path(tmp, 'profile').as_uri()}",
                   "--convert-to", "pdf", "--outdir", tmp, str(src)]
        elif powerpoint():
            script = Path(tmp) / "pdf.ps1"
            script.write_text(POWERSHELL, encoding="utf-8")
            made = Path(tmp) / "out.pdf"
            cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                   "-Src", str(src), "-Dst", str(made)]
        else:
            raise RuntimeError("the hub's computer has neither LibreOffice nor PowerPoint to show it: download it")
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0  # no console flashing on the screen
        p = await asyncio.create_subprocess_exec(*cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                 stderr=subprocess.STDOUT, creationflags=flags)
        try:
            said, _ = await asyncio.wait_for(p.communicate(), TIMEOUT)
        except asyncio.TimeoutError:
            p.kill()
            raise RuntimeError(f"{who} took more than {TIMEOUT // 60} minutes over it") from None
        if p.returncode != 0 or not made.is_file():
            text = said.decode(errors="replace").strip() if said else ""
            log.warning("%s could not convert %s (exit %s): %s", who, src.name, p.returncode, text)
            last = [x for x in text.splitlines() if x.strip()][-1:]
            raise RuntimeError(f"{who} could not make it into pages" + (f": {last[0].strip()[:400]}" if last else ""))
        os.replace(made, out)
        return not office and bool(said) and said.strip().endswith(b"repaired")


def prune() -> None:
    """At most KEEP PDFs: those shown last stay (each showing touches its PDF), with their marks."""
    pdfs = sorted(folder().glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in pdfs[KEEP:]:
        p.unlink(missing_ok=True)
        p.with_suffix(".repaired").unlink(missing_ok=True)
