"""Generate a >100k-row XLSX (also >10 MB) and verify ingestion, pagination and search."""
import os
import pathlib
import shutil
import tempfile
import time
import zipfile

from repertorium.ingest import IngestService
from repertorium.paths import DataPaths


def main():
    base = pathlib.Path(tempfile.mkdtemp(prefix="ingest-large-"))
    xlsx = base / "大表_100050行.xlsx"
    rows = 100050
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types '
          'xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
          '</Types>')
    root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
                 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                 '</Relationships>')
    ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="%s" xmlns:r="%s">'
          '<sheets><sheet name="大表" sheetId="1" r:id="rId1"/></sheets></workbook>' % (ns, rns))
    wbrels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships '
              'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
              '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
              '</Relationships>')
    start = time.time()
    with zipfile.ZipFile(xlsx, "w", compression=zipfile.ZIP_STORED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", wbrels)
        with z.open("xl/worksheets/sheet1.xml", "w") as f:
            f.write(('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="%s"><sheetData>' % ns).encode())
            f.write('<row r="1"><c r="A1" t="inlineStr"><is><t>序号</t></is></c>'
                    '<c r="B1" t="inlineStr"><is><t>名称</t></is></c>'
                    '<c r="C1" t="inlineStr"><is><t>金额</t></is></c>'
                    '<c r="D1" t="inlineStr"><is><t>备注</t></is></c></row>'.encode())
            for i in range(1, rows + 1):
                remark = "大表检索标记" if i == rows else "备注%d" % i
                xml = ('<row r="%d"><c r="A%d"><v>%d</v></c>'
                       '<c r="B%d" t="inlineStr"><is><t>名称%d</t></is></c>'
                       '<c r="C%d"><v>%d.50</v></c>'
                       '<c r="D%d" t="inlineStr"><is><t>%s</t></is></c></row>' % (
                           i + 1, i + 1, i, i + 1, i, i + 1, i, i + 1, remark))
                f.write(xml.encode())
            f.write(b"</sheetData></worksheet>")
    gen = time.time() - start
    print("xlsx", xlsx.stat().st_size, "bytes generation", round(gen, 2), "s", flush=True)
    paths = DataPaths(base / "data")
    svc = IngestService(paths)
    staging = paths.staging / "large.bin"
    shutil.copyfile(xlsx, staging)
    t0 = time.time()
    q = svc.enqueue_import(xlsx.name, str(staging))
    j = svc.wait_job(q["job_id"], timeout=280)
    elapsed = time.time() - t0
    print("job", j["status"], "time", round(elapsed, 2), "error", j.get("error_code"), j.get("message"), flush=True)
    try:
        if j["status"] in ("completed", "partial"):
            d, v = svc.store.resolve_version(j["result"]["document_id"])
            t = svc.store.list_tables(v["id"])[0]
            print("doc", v["id"], "tables", len(svc.store.list_tables(v["id"])), "rows", t["row_count"],
                  "cols", t["col_count"], "headers", t["headers"], "status", v["status"], flush=True)
            last = svc.store.get_rows(t["id"], 100000, 100)
            print("page@100000 count", len(last), "first", last[0]["original_row"], "last", last[-1]["original_row"],
                  last[-1]["cells"][1]["display"], last[-1]["cells"][3]["display"], flush=True)
            hits, total = svc.store.search("大表检索标记")
            print("search hits", total, "locator", hits[0]["locator"] if hits else None, flush=True)
            groups, group_total = svc.store.search_grouped("序号 大表检索标记", limit=10, per_document=5)
            print("grouped search docs", group_total, "groups", len(groups),
                  "filename", groups[0]["filename"] if groups else None,
                  "match_count", groups[0]["match_count"] if groups else None,
                  "shown", groups[0]["shown_match_count"] if groups else None, flush=True)
            print("db bytes", paths.db.stat().st_size, flush=True)
    finally:
        svc.shutdown()
    print("BASE", base, flush=True)


if __name__ == "__main__":
    main()
