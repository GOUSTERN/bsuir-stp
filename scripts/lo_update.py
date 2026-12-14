#!/usr/bin/env python3
"""Update ODT indexes (contents) and optionally export PDF via LibreOffice UNO.

Run with a Python that can import uno (usually /usr/bin/python3).
"""
import os, shutil, subprocess, sys, tempfile, time

import uno
from com.sun.star.beans import PropertyValue


def main():
    odt = sys.argv[1]
    pdf = sys.argv[2] if len(sys.argv) > 2 else None
    port = 2002 + (os.getpid() % 1000)
    profile = tempfile.mkdtemp(prefix="lo_profile_")
    proc = subprocess.Popen(
        ["soffice", "--headless", "--invisible", "--norestore", "--nologo",
         f"-env:UserInstallation=file://{profile}",
         f"--accept=socket,host=localhost,port={port};urp;"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        local = uno.getComponentContext()
        resolver = local.ServiceManager.createInstanceWithContext(
            "com.sun.star.bridge.UnoUrlResolver", local)
        ctx = None
        for _ in range(150):
            try:
                ctx = resolver.resolve(
                    f"uno:socket,host=localhost,port={port};urp;StarOffice.ComponentContext")
                break
            except Exception:
                time.sleep(0.2)
        if ctx is None:
            raise RuntimeError("cannot connect to LibreOffice")
        desktop = ctx.ServiceManager.createInstanceWithContext(
            "com.sun.star.frame.Desktop", ctx)
        url = uno.systemPathToFileUrl(os.path.abspath(odt))
        doc = desktop.loadComponentFromURL(url, "_blank", 0, ())
        idx = doc.getDocumentIndexes()
        for i in range(idx.getCount()):
            index = idx.getByIndex(i)
            index.update()
            try:
                index.Title = ""
            except Exception:
                pass
        doc.refresh()
        if pdf:
            doc.storeToURL(uno.systemPathToFileUrl(os.path.abspath(pdf)),
                           (PropertyValue(Name="FilterName", Value="writer_pdf_Export"),))
        doc.store()
        doc.close(True)
    finally:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


if __name__ == "__main__":
    main()
