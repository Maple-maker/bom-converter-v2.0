import os, re, math, csv, tempfile
from collections import OrderedDict

import streamlit as st
import yaml

# PDF libs
import fitz  # PyMuPDF
from pypdf import PdfReader, PdfWriter, PageObject
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch

# Excel
import pandas as pd

__VERSION__ = "2025-12-31.single.v1"

BADWORDS = [
    "END ITEM","PUB","PAGE","DATE","IMAGE","FIG","NOTE","COMPONENT OF END",
    "COEI","BOM","LOCATION","LOCID","WTY","ARC","CIIC","UI","SCMC",
    "COMPONENT LISTING","HAND RECEIPT","BASIC ISSUE ITEMS","COMPONENTS OF END ITEM",
    "COMPONENT LISTING / HAND RECEIPT"
]

DEFAULT_CFG = {
    "items_per_page": 18,
    "unit_of_issue": "EA",
    "running_spares": "0",
    "qty_max_reasonable": 999,
    "layout": {
        "x_a_center": 1.05,
        "x_b": 1.55,
        "x_c_center": 6.42,
        "x_d_center": 7.28,
        "x_e": 8.05,
        "x_f": 8.68,
        "top": 7.00,
        "bottom": 0.95,
        "y_block_shift": 0.12
    }
}

def clean_mat(token: str) -> str:
    token = str(token).split("-C")[0]
    return re.sub(r"[^0-9A-Za-z/\\-]", "", token)

def _group_words_to_lines(words, y_tol=3.0):
    lines = []
    for w in sorted(words, key=lambda w: (round((w[1]+w[3])/2.0, 1), w[0])):
        x0,y0,x1,y1,t,*_ = w
        y = (y0+y1)/2.0
        if not lines or abs(lines[-1]["y"]-y) > y_tol:
            lines.append({"y": y, "w": [(x0, t)]})
        else:
            lines[-1]["w"].append((x0, t))
    return lines

def extract_items_from_pdf(pdf_path: str, start_page: int = 0):
    """
    Robust-ish text-based extractor that assumes BOM columns:
      - Material/NSN on left
      - Description in middle
      - OH QTY on far right
    IMPORTANT: This requires a text layer. If your PDF is a scan, run OCR before uploading.
    """
    doc = fitz.open(pdf_path)
    items = []
    for pi in range(start_page, doc.page_count):
        page = doc.load_page(pi)
        words = page.get_text("words")
        if not words:
            continue
        W = page.rect.width
        # Column split points (relative)
        cols = {"MAT": (0.06*W, 0.32*W), "DESC": (0.33*W, 0.82*W), "QTY": (0.83*W, 0.98*W)}
        lines = _group_words_to_lines(words, y_tol=3.0)
        for L in lines:
            toks = sorted(L["w"], key=lambda z: z[0])
            mat = " ".join([t for x,t in toks if cols["MAT"][0] <= x <= cols["MAT"][1]]).strip()
            desc = " ".join([t for x,t in toks if cols["DESC"][0] <= x <= cols["DESC"][1]]).strip()
            qtys = " ".join([t for x,t in toks if cols["QTY"][0] <= x <= cols["QTY"][1]]).strip()

            if not mat or not desc or not qtys:
                continue

            up = (mat + " " + desc).upper()
            if any(b in up for b in BADWORDS):
                continue

            mat_tok = clean_mat(mat.split()[0])
            nums = re.findall(r"\d+", qtys)
            if not nums:
                continue
            qty = int(nums[-1])
            if qty <= 0:
                continue

            items.append({"mat": mat_tok, "desc": re.sub(r"\s{2,}", " ", desc).strip(), "qty": qty})

    doc.close()
    return items

def extract_items_from_excel(xlsx_path: str, sheet_name: str | None, desc_header: str, mat_header: str, qty_header: str):
    df = pd.read_excel(xlsx_path, sheet_name=sheet_name)  # type: ignore
    # normalize columns
    cols = {c.strip(): c for c in df.columns}
    if desc_header not in cols or mat_header not in cols or qty_header not in cols:
        raise ValueError(f"Excel headers not found. Need: {desc_header}, {mat_header}, {qty_header}. Found: {list(df.columns)}")
    dcol, mcol, qcol = cols[desc_header], cols[mat_header], cols[qty_header]
    out = []
    for _, row in df.iterrows():
        desc = str(row[dcol]).strip()
        mat = clean_mat(str(row[mcol]).strip())
        try:
            qty = int(float(row[qcol]))
        except Exception:
            continue
        if not desc or not mat or qty <= 0:
            continue
        out.append({"mat": mat, "desc": desc, "qty": qty})
    return out

def aggregate(items):
    agg = OrderedDict()
    for it in items:
        key = (it["mat"], it["desc"])
        agg[key] = agg.get(key, 0) + int(it["qty"])
    return [{"mat": k[0], "desc": k[1], "qty": v} for k,v in agg.items()]

def write_audit(items, out_csv_path, qty_max=999):
    with open(out_csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["line","mat","desc","qty","flag"])
        for i,it in enumerate(items, start=1):
            flag = "SUSPICIOUS_QTY" if it["qty"] > qty_max else ""
            w.writerow([i, it["mat"], it["desc"], it["qty"], flag])

def draw_overlay(overlay_pdf, items, cfg, label="NSN"):
    L = cfg["layout"]
    ipp = int(cfg["items_per_page"])
    unit = cfg["unit_of_issue"]
    spares = cfg["running_spares"]

    c = canvas.Canvas(overlay_pdf, pagesize=letter)

    x_a = L["x_a_center"] * inch
    x_b = L["x_b"] * inch
    x_c = L["x_c_center"] * inch
    x_d = L["x_d_center"] * inch
    x_e = L["x_e"] * inch
    x_f = L["x_f"] * inch

    top = L["top"] * inch
    bottom = L["bottom"] * inch
    y_shift = L["y_block_shift"] * inch

    row_h = (top - bottom) / ipp
    total_pages = max(1, math.ceil(len(items) / ipp))

    for p in range(total_pages):
        start, end = p * ipp, min((p + 1) * ipp, len(items))
        y = top - row_h - y_shift
        for idx in range(start, end):
            it = items[idx]
            line_no = idx + 1

            c.setFont("Helvetica", 9)
            num = str(line_no)
            c.drawString(x_a - c.stringWidth(num, "Helvetica", 9)/2.0, y, num)

            c.setFont("Helvetica", 9)
            c.drawString(x_b, y, it["desc"][:90])
            c.setFont("Helvetica", 8)
            c.drawString(x_b, y - 12, f"{label}: {it['mat']}")

            c.setFont("Helvetica", 9)
            c.drawString(x_c - c.stringWidth(unit, "Helvetica", 9)/2.0, y, unit)

            q = str(it["qty"])
            c.drawString(x_d - c.stringWidth(q, "Helvetica", 9)/2.0, y, q)
            c.drawString(x_e, y, spares)
            c.drawString(x_f, y, q)

            y -= row_h
        c.showPage()
    c.save()

def merge_template(template_pdf, overlay_pdf, out_pdf):
    reader_template = PdfReader(template_pdf)
    reader_overlay = PdfReader(overlay_pdf)
    writer = PdfWriter()
    base = reader_template.pages[0]
    for ov in reader_overlay.pages:
        merged = PageObject.create_blank_page(width=base.mediabox.width, height=base.mediabox.height)
        merged.merge_page(base)
        merged.merge_page(ov)
        writer.add_page(merged)
    with open(out_pdf, "wb") as f:
        writer.write(f)

def generate_dd1750(bom_path, bom_kind, template_pdf, cfg, label, start_page, excel_map, out_pdf, out_csv):
    if bom_kind == "pdf":
        raw = extract_items_from_pdf(bom_path, start_page=start_page)
    else:
        raw = extract_items_from_excel(
            bom_path,
            sheet_name=excel_map["sheet_name"] or None,
            desc_header=excel_map["desc_header"],
            mat_header=excel_map["mat_header"],
            qty_header=excel_map["qty_header"],
        )
    items = aggregate(raw)

    write_audit(items, out_csv, int(cfg.get("qty_max_reasonable", 999)))

    overlay_tmp = os.path.splitext(out_pdf)[0] + "_OVERLAY.pdf"
    draw_overlay(overlay_tmp, items, cfg, label=label)
    merge_template(template_pdf, overlay_tmp, out_pdf)
    return items

def merge_dd1750_pdfs(pdf_paths, out_pdf, keep_all_pages=False):
    writer = PdfWriter()
    for p in pdf_paths:
        r = PdfReader(p)
        if len(r.pages) == 0:
            continue
        if keep_all_pages:
            for pg in r.pages:
                writer.add_page(pg)
        else:
            writer.add_page(r.pages[0])
    with open(out_pdf, "wb") as f:
        writer.write(f)

# ---------------- UI ----------------
st.set_page_config(page_title="BOM-to-1750 (Single)", layout="wide")
st.title("BOM-to-1750 (Single-file build)")
st.caption(f"Version: {__VERSION__}")

cfg = DEFAULT_CFG

tab1, tab2 = st.tabs(["Generate DD1750", "Merge existing DD1750 PDFs"])

with tab1:
    c1, c2 = st.columns(2)
    with c1:
        bom_file = st.file_uploader("Upload BOM (PDF or Excel)", type=["pdf", "xlsx", "xls"])
    with c2:
        template_file = st.file_uploader("Upload blank DD1750 template PDF", type=["pdf"])

    st.subheader("Options")
    left, right = st.columns(2)
    with left:
        label = st.selectbox("Label under description", ["NSN", "SN"], index=0)
        start_page = st.number_input("Start parsing PDF at page (0-based)", min_value=0, value=0, step=1)
        st.caption("If your BOM has a cover page that breaks parsing, set start page to 1.")
    with right:
        st.markdown("**Excel mapping (only used if BOM is Excel):**")
        sheet_name = st.text_input("Sheet name (blank = active/default sheet)", value="")
        desc_header = st.text_input("Description header", value="Description")
        mat_header = st.text_input("Material/NSN header", value="Material")
        qty_header = st.text_input("Qty header", value="OH QTY")

    if st.button("Generate DD1750", type="primary", disabled=not (bom_file and template_file)):
        with tempfile.TemporaryDirectory() as td:
            bom_path = os.path.join(td, bom_file.name)
            tpl_path = os.path.join(td, template_file.name)
            with open(bom_path, "wb") as f:
                f.write(bom_file.read())
            with open(tpl_path, "wb") as f:
                f.write(template_file.read())

            bom_kind = "pdf" if bom_path.lower().endswith(".pdf") else "excel"

            out_pdf = os.path.join(td, "DD1750_OUTPUT.pdf")
            out_csv = os.path.join(td, "DD1750_AUDIT.csv")

            try:
                items = generate_dd1750(
                    bom_path=bom_path,
                    bom_kind=bom_kind,
                    template_pdf=tpl_path,
                    cfg=cfg,
                    label=label,
                    start_page=int(start_page),
                    excel_map={
                        "sheet_name": sheet_name,
                        "desc_header": desc_header,
                        "mat_header": mat_header,
                        "qty_header": qty_header,
                    },
                    out_pdf=out_pdf,
                    out_csv=out_csv,
                )
            except Exception as e:
                st.error(f"Generation failed: {e}")
                st.exception(e)
                st.info("If your PDF is a scanned image (no selectable text), run OCR on it first (Adobe/Acrobat OCR) and re-upload.")
            else:
                st.success(f"Generated {len(items)} aggregated line items.")
                with open(out_pdf, "rb") as f:
                    st.download_button("Download DD1750 PDF", f, file_name="DD1750_OUTPUT.pdf", mime="application/pdf")
                with open(out_csv, "rb") as f:
                    st.download_button("Download AUDIT CSV", f, file_name="DD1750_AUDIT.csv", mime="text/csv")

with tab2:
    st.subheader("Merge existing DD1750 PDFs into one file")
    pdfs = st.file_uploader("Upload DD1750 PDFs", type=["pdf"], accept_multiple_files=True)
    keep_all = st.checkbox("Keep all pages from each PDF (OFF keeps only page 1 from each file)", value=False)

    if st.button("Merge PDFs", disabled=not pdfs):
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for fobj in pdfs:
                p = os.path.join(td, fobj.name)
                with open(p, "wb") as f:
                    f.write(fobj.read())
                paths.append(p)
            out_pdf = os.path.join(td, "DD1750_MERGED.pdf")
            try:
                merge_dd1750_pdfs(paths, out_pdf, keep_all_pages=keep_all)
            except Exception as e:
                st.error(f"Merge failed: {e}")
                st.exception(e)
            else:
                with open(out_pdf, "rb") as f:
                    st.download_button("Download merged PDF", f, file_name="DD1750_MERGED.pdf", mime="application/pdf")
