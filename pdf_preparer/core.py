"""
PDF Preparer - Core Processing Pipeline

Preprocesses large PDFs into Claude-friendly packages:
  - Compressed PDF
  - Extracted text file
  - Individual page images (JPG)
  - Contact sheet(s) with labeled thumbnails

This gives Claude (or any LLM) an index to skim, then selectively
deep-dive into specific pages rather than consuming the entire document.
"""

import os
import shutil
import subprocess
import logging
import json
import hashlib
from pathlib import Path
from dataclasses import dataclass, field, asdict
from typing import Optional
from datetime import datetime

try:
    import fitz  # pymupdf
except ImportError:
    fitz = None

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None

try:
    import pytesseract
except ImportError:
    pytesseract = None

logger = logging.getLogger("pdf_preparer")


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

@dataclass
class PrepConfig:
    """Configuration for the PDF preparation pipeline."""

    # Page image output
    page_dpi: int = 150              # DPI for individual page images
    page_max_width: int = 1200       # Max pixel width for page images
    page_quality: int = 85           # JPEG quality for page images

    # Contact sheet
    thumb_width: int = 180           # Thumbnail width in pixels
    thumb_height: int = 233          # Thumbnail height (letter aspect ~0.773)
    sheet_columns: int = 5           # Thumbnails per row
    sheet_rows: int = 6              # Rows per contact sheet
    sheet_margin: int = 30           # Margin around sheet edges
    sheet_padding: int = 15          # Padding between thumbnails
    label_height: int = 24           # Height reserved for filename label
    sheet_bg_color: str = "#FFFFFF"  # Contact sheet background
    thumb_border_color: str = "#999999"  # Thumbnail border color
    label_font_size: int = 13        # Font size for page labels

    # Compression
    compress_pdf: bool = True        # Whether to compress the PDF
    use_ghostscript: bool = False    # Use ghostscript for heavier compression
    gs_quality: str = "ebook"        # ghostscript quality preset

    # OCR
    ocr_if_needed: bool = True       # Auto-OCR if no embedded text found
    ocr_language: str = "eng"        # Tesseract language
    text_threshold: int = 50         # Min chars/page to consider "has text"
    tesseract_cmd: Optional[str] = None  # Path to tesseract executable (auto-detect if None)

    # Output
    output_dir: Optional[str] = None  # Override output directory

    @classmethod
    def overview(cls) -> "PrepConfig":
        """Default 5x6 grid — good for visually distinct pages (branding, slides)."""
        return cls()

    @classmethod
    def dense(cls) -> "PrepConfig":
        """Larger thumbnails in a 3x4 grid — better for text-heavy documents
        where you need to read headings and distinguish similar-looking pages."""
        return cls(
            thumb_width=280,
            thumb_height=362,
            sheet_columns=3,
            sheet_rows=4,
            sheet_padding=20,
            label_font_size=14,
        )


@dataclass
class PrepResult:
    """Result of a PDF preparation run."""

    document_id: str = ""
    source_pdf: str = ""
    source_size_mb: float = 0.0
    compressed_pdf: str = ""
    compressed_size_mb: float = 0.0
    text_file: str = ""
    text_chars: int = 0
    pages_dir: str = ""
    page_count: int = 0
    contact_sheets: list = field(default_factory=list)
    contact_sheet_count: int = 0
    was_ocrd: bool = False
    output_dir: str = ""
    created_at: str = ""
    errors: list = field(default_factory=list)

    def to_dict(self):
        """Serialize to dict with paths relative to output_dir for portability."""
        d = asdict(self)
        if self.output_dir:
            out = Path(self.output_dir)
            # Convert internal paths to relative
            for key in ("compressed_pdf", "text_file", "pages_dir"):
                if d[key]:
                    try:
                        d[key] = str(Path(d[key]).relative_to(out))
                    except ValueError:
                        pass  # Keep absolute if not under output_dir
            if d["contact_sheets"]:
                rel_sheets = []
                for s in d["contact_sheets"]:
                    try:
                        rel_sheets.append(str(Path(s).relative_to(out)))
                    except ValueError:
                        rel_sheets.append(s)
                d["contact_sheets"] = rel_sheets
            # source_pdf stays absolute (it's outside the output dir)
        return d

    def summary(self) -> str:
        lines = [
            f"PDF Prepared: {Path(self.source_pdf).name}",
            f"  Document ID:    {self.document_id}",
            f"  Pages:          {self.page_count}",
            f"  Source size:    {self.source_size_mb:.1f} MB",
            f"  Compressed:     {self.compressed_size_mb:.1f} MB",
            f"  Text extracted: {self.text_chars:,} chars",
            f"  OCR applied:    {'Yes' if self.was_ocrd else 'No'}",
            f"  Contact sheets: {self.contact_sheet_count}",
            f"  Output:         {self.output_dir}",
        ]
        if self.errors:
            lines.append(f"  Warnings:       {len(self.errors)}")
            for e in self.errors:
                lines.append(f"    - {e}")
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Pipeline
# ---------------------------------------------------------------------------

class PDFPreparer:
    """Main pipeline for preparing PDFs."""

    def __init__(self, config: Optional[PrepConfig] = None):
        self.config = config or PrepConfig()
        self._check_dependencies()

    def _check_dependencies(self):
        if fitz is None:
            raise ImportError(
                "pymupdf is required: pip install pymupdf"
            )
        if Image is None:
            raise ImportError(
                "Pillow is required: pip install Pillow"
            )

    def prepare(self, pdf_path: str, output_dir: Optional[str] = None) -> PrepResult:
        """
        Run the full preparation pipeline on a PDF.

        Args:
            pdf_path: Path to the source PDF
            output_dir: Where to write outputs (default: alongside source)

        Returns:
            PrepResult with paths to all generated files
        """
        pdf_path = Path(pdf_path).resolve()
        if not pdf_path.exists():
            raise FileNotFoundError(f"PDF not found: {pdf_path}")

        result = PrepResult(
            source_pdf=str(pdf_path),
            source_size_mb=pdf_path.stat().st_size / (1024 * 1024),
            created_at=datetime.now().isoformat(),
        )

        # Generate a document ID from filename + hash
        file_hash = hashlib.md5(pdf_path.read_bytes()[:8192]).hexdigest()[:8]
        doc_name = pdf_path.stem
        result.document_id = f"{doc_name}_{file_hash}"

        # Set up output directory
        if output_dir:
            out = Path(output_dir)
        elif self.config.output_dir:
            out = Path(self.config.output_dir)
        else:
            out = pdf_path.parent / f"{doc_name}_prepared"

        out.mkdir(parents=True, exist_ok=True)
        pages_dir = out / "pages"
        pages_dir.mkdir(exist_ok=True)
        result.output_dir = str(out)
        result.pages_dir = str(pages_dir)

        logger.info(f"Preparing: {pdf_path.name} → {out}")

        # Step 1: Open and optionally compress
        doc = fitz.open(str(pdf_path))
        result.page_count = len(doc)
        logger.info(f"  Pages: {result.page_count}")

        compressed_path = out / f"{doc_name}_compressed.pdf"
        self._compress_pdf(doc, pdf_path, compressed_path, result)

        # Step 2: Check for text / OCR
        text_content = self._extract_text(doc, result)

        if self.config.ocr_if_needed and self._needs_ocr(text_content, result.page_count):
            logger.info("  Minimal text detected — running OCR...")
            text_content = self._run_ocr(pdf_path, compressed_path, result)

        # Step 3: Save text file
        text_path = out / f"{doc_name}_text.txt"
        text_path.write_text(text_content, encoding="utf-8")
        result.text_file = str(text_path)
        result.text_chars = len(text_content)
        logger.info(f"  Text: {result.text_chars:,} chars")

        # Step 4: Render pages as individual JPGs
        self._render_pages(doc, pages_dir, result)

        # Step 5: Generate contact sheets
        self._make_contact_sheets(pages_dir, out, doc_name, result)

        # Save manifest
        manifest_path = out / "manifest.json"
        manifest_path.write_text(
            json.dumps(result.to_dict(), indent=2),
            encoding="utf-8"
        )

        doc.close()
        logger.info(f"  Done! Output: {out}")
        return result

    # ------ Step 1: Compression ------

    def _compress_pdf(self, doc, source_path: Path, dest_path: Path, result: PrepResult):
        """Compress the PDF, trying ghostscript first if configured."""
        if not self.config.compress_pdf:
            shutil.copy2(source_path, dest_path)
            result.compressed_pdf = str(dest_path)
            result.compressed_size_mb = result.source_size_mb
            return

        if self.config.use_ghostscript and shutil.which("gs"):
            try:
                self._compress_with_gs(source_path, dest_path, result)
                return
            except Exception as e:
                logger.warning(f"  Ghostscript compression failed: {e}")
                result.errors.append(f"GS compression failed: {e}")

        # Fallback: pymupdf garbage collection + deflate
        try:
            doc.save(
                str(dest_path),
                garbage=4,         # Max garbage collection
                deflate=True,      # Compress streams
                clean=True,        # Clean unused objects
            )
            result.compressed_pdf = str(dest_path)
            result.compressed_size_mb = dest_path.stat().st_size / (1024 * 1024)
            pct = (1 - result.compressed_size_mb / max(result.source_size_mb, 0.001)) * 100
            logger.info(f"  Compressed: {result.source_size_mb:.1f}MB → {result.compressed_size_mb:.1f}MB ({pct:.0f}% reduction)")
        except Exception as e:
            logger.warning(f"  Compression failed, copying original: {e}")
            result.errors.append(f"Compression failed: {e}")
            shutil.copy2(source_path, dest_path)
            result.compressed_pdf = str(dest_path)
            result.compressed_size_mb = result.source_size_mb

    def _compress_with_gs(self, source: Path, dest: Path, result: PrepResult):
        """Use ghostscript for heavier compression."""
        quality_map = {
            "screen": "/screen",
            "ebook": "/ebook",
            "printer": "/printer",
            "prepress": "/prepress",
        }
        setting = quality_map.get(self.config.gs_quality, "/ebook")

        cmd = [
            "gs", "-sDEVICE=pdfwrite", "-dCompatibilityLevel=1.4",
            f"-dPDFSETTINGS={setting}",
            "-dNOPAUSE", "-dQUIET", "-dBATCH",
            f"-sOutputFile={dest}",
            str(source),
        ]
        subprocess.run(cmd, check=True, capture_output=True)
        result.compressed_pdf = str(dest)
        result.compressed_size_mb = dest.stat().st_size / (1024 * 1024)
        pct = (1 - result.compressed_size_mb / max(result.source_size_mb, 0.001)) * 100
        logger.info(f"  GS Compressed: {result.source_size_mb:.1f}MB → {result.compressed_size_mb:.1f}MB ({pct:.0f}% reduction)")

    # ------ Step 2: Text Extraction ------

    def _extract_text(self, doc, result: PrepResult) -> str:
        """Extract text from all pages."""
        texts = []
        for i, page in enumerate(doc):
            page_text = page.get_text("text")
            if page_text.strip():
                texts.append(f"--- Page {i + 1} ---\n{page_text.strip()}")
            else:
                texts.append(f"--- Page {i + 1} ---\n[no text content]")
        return "\n\n".join(texts)

    def _needs_ocr(self, text: str, page_count: int) -> bool:
        """Determine if the document needs OCR."""
        # Strip out our page markers to count actual content
        content_chars = sum(
            len(line)
            for line in text.split("\n")
            if not line.startswith("--- Page") and line.strip() != "[no text content]"
        )
        avg_chars = content_chars / max(page_count, 1)
        logger.info(f"  Avg chars/page: {avg_chars:.0f} (threshold: {self.config.text_threshold})")
        return avg_chars < self.config.text_threshold

    def _run_ocr(self, source_pdf: Path, compressed_pdf: Path, result: PrepResult) -> str:
        """Run OCR on the PDF and re-extract text."""
        result.was_ocrd = True

        # Resolve tesseract path before any OCR attempt
        self._configure_tesseract(result)

        # Try ocrmypdf first (best quality)
        ocrmypdf_cmd = shutil.which("ocrmypdf")
        if ocrmypdf_cmd:
            try:
                ocr_output = compressed_pdf.parent / f"{compressed_pdf.stem}_ocr.pdf"
                cmd = [
                    ocrmypdf_cmd,
                    "--force-ocr",
                    "-l", self.config.ocr_language,
                    "--optimize", "1",
                    "--quiet",
                    str(source_pdf),
                    str(ocr_output),
                ]

                # If we found tesseract at a non-PATH location, tell ocrmypdf
                tess_path = self._find_tesseract()
                env = None
                if tess_path:
                    tess_dir = str(Path(tess_path).parent)
                    env = {**os.environ, "PATH": tess_dir + os.pathsep + os.environ.get("PATH", "")}

                subprocess.run(cmd, check=True, capture_output=True, env=env)

                # Replace compressed with OCR'd version
                shutil.move(str(ocr_output), str(compressed_pdf))
                result.compressed_size_mb = compressed_pdf.stat().st_size / (1024 * 1024)

                # Re-extract text from OCR'd PDF
                doc = fitz.open(str(compressed_pdf))
                text = self._extract_text(doc, result)
                doc.close()
                logger.info("  OCR complete (ocrmypdf)")
                return text

            except Exception as e:
                logger.warning(f"  ocrmypdf failed: {e}")
                result.errors.append(f"ocrmypdf failed: {e}")

        # Fallback: pytesseract page-by-page
        if pytesseract is not None:
            try:
                return self._ocr_with_pytesseract(source_pdf, result)
            except Exception as e:
                logger.warning(f"  pytesseract failed: {e}")
                result.errors.append(f"pytesseract OCR failed: {e}")

        result.errors.append("No OCR engine available (install ocrmypdf or pytesseract)")
        return self._extract_text(fitz.open(str(source_pdf)), result)

    def _find_tesseract(self) -> Optional[str]:
        """Find the tesseract executable, checking config, PATH, and common install locations."""
        # 1. Explicit config
        if self.config.tesseract_cmd:
            if os.path.isfile(self.config.tesseract_cmd):
                return self.config.tesseract_cmd

        # 2. Already on PATH
        on_path = shutil.which("tesseract")
        if on_path:
            return on_path

        # 3. Common Windows install locations
        common_paths = [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
            os.path.expandvars(r"%USERPROFILE%\AppData\Local\Tesseract-OCR\tesseract.exe"),
            # Chocolatey install
            r"C:\ProgramData\chocolatey\bin\tesseract.exe",
            # Scoop install
            os.path.expandvars(r"%USERPROFILE%\scoop\apps\tesseract\current\tesseract.exe"),
        ]

        # Common Linux/macOS locations (usually on PATH, but just in case)
        common_paths.extend([
            "/usr/bin/tesseract",
            "/usr/local/bin/tesseract",
            "/opt/homebrew/bin/tesseract",
        ])

        for p in common_paths:
            if os.path.isfile(p):
                return p

        return None

    def _configure_tesseract(self, result: PrepResult):
        """Set up pytesseract with the correct tesseract path."""
        if pytesseract is None:
            return

        tess_path = self._find_tesseract()
        if tess_path:
            pytesseract.pytesseract.tesseract_cmd = tess_path
            logger.info(f"  Tesseract found: {tess_path}")
        else:
            logger.warning("  Tesseract not found on PATH or common locations")
            if not self.config.tesseract_cmd:
                result.errors.append(
                    "Tesseract not found. Install it or set tesseract_cmd in config. "
                    "Windows: choco install tesseract | "
                    "Or set tesseract_cmd='C:\\\\Program Files\\\\Tesseract-OCR\\\\tesseract.exe'"
                )

    def _ocr_with_pytesseract(self, pdf_path: Path, result: PrepResult) -> str:
        """OCR using pytesseract, page by page."""
        doc = fitz.open(str(pdf_path))
        texts = []

        for i, page in enumerate(doc):
            # Render page at higher DPI for OCR quality
            mat = fitz.Matrix(300 / 72, 300 / 72)
            pix = page.get_pixmap(matrix=mat)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

            page_text = pytesseract.image_to_string(
                img, lang=self.config.ocr_language
            )
            if page_text.strip():
                texts.append(f"--- Page {i + 1} ---\n{page_text.strip()}")
            else:
                texts.append(f"--- Page {i + 1} ---\n[no text content]")

        doc.close()
        logger.info("  OCR complete (pytesseract)")
        return "\n\n".join(texts)

    # ------ Step 4: Page Rendering ------

    def _render_pages(self, doc, pages_dir: Path, result: PrepResult):
        """Render each page as a JPEG."""
        zoom = self.config.page_dpi / 72
        mat = fitz.Matrix(zoom, zoom)

        for i, page in enumerate(doc):
            pix = page.get_pixmap(matrix=mat)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

            # Resize if too wide
            if img.width > self.config.page_max_width:
                ratio = self.config.page_max_width / img.width
                new_h = int(img.height * ratio)
                img = img.resize(
                    (self.config.page_max_width, new_h),
                    Image.LANCZOS,
                )

            page_path = pages_dir / f"page_{i + 1:04d}.jpg"
            img.save(str(page_path), "JPEG", quality=self.config.page_quality)

        logger.info(f"  Pages rendered: {result.page_count} JPGs at {self.config.page_dpi} DPI")

    # ------ Step 5: Contact Sheets ------

    def _make_contact_sheets(self, pages_dir: Path, output_dir: Path, doc_name: str, result: PrepResult):
        """Generate contact sheet(s) with labeled thumbnails."""
        page_files = sorted(pages_dir.glob("page_*.jpg"))
        if not page_files:
            result.errors.append("No page images found for contact sheet")
            return

        per_sheet = self.config.sheet_columns * self.config.sheet_rows
        sheets = []

        # Try to load a nice font, fall back to default
        font = self._get_font()

        for sheet_idx in range(0, len(page_files), per_sheet):
            batch = page_files[sheet_idx : sheet_idx + per_sheet]
            sheet_num = (sheet_idx // per_sheet) + 1

            sheet_img = self._render_one_contact_sheet(batch, font, sheet_idx)
            sheet_path = output_dir / f"{doc_name}_contact_{sheet_num:03d}.jpg"
            sheet_img.save(str(sheet_path), "JPEG", quality=92)
            sheets.append(str(sheet_path))

        result.contact_sheets = sheets
        result.contact_sheet_count = len(sheets)
        logger.info(f"  Contact sheets: {len(sheets)}")

    def _render_one_contact_sheet(self, page_files: list, font, start_offset: int) -> Image.Image:
        """Render a single contact sheet image."""
        cfg = self.config
        cols = cfg.sheet_columns
        rows = cfg.sheet_rows

        cell_w = cfg.thumb_width + cfg.sheet_padding
        cell_h = cfg.thumb_height + cfg.label_height + cfg.sheet_padding

        sheet_w = cfg.sheet_margin * 2 + cols * cell_w
        sheet_h = cfg.sheet_margin * 2 + rows * cell_h

        sheet = Image.new("RGB", (sheet_w, sheet_h), cfg.sheet_bg_color)
        draw = ImageDraw.Draw(sheet)

        for idx, page_file in enumerate(page_files):
            row = idx // cols
            col = idx % cols

            x = cfg.sheet_margin + col * cell_w
            y = cfg.sheet_margin + row * cell_h

            # Load and resize thumbnail
            try:
                thumb = Image.open(page_file)
                thumb.thumbnail(
                    (cfg.thumb_width, cfg.thumb_height),
                    Image.LANCZOS,
                )

                # Center the thumbnail in its cell
                tx = x + (cfg.thumb_width - thumb.width) // 2
                ty = y + (cfg.thumb_height - thumb.height) // 2

                # Border around thumbnail (2px for clear separation)
                draw.rectangle(
                    [tx - 2, ty - 2, tx + thumb.width + 1, ty + thumb.height + 1],
                    outline=cfg.thumb_border_color,
                    width=2,
                )
                sheet.paste(thumb, (tx, ty))

            except Exception as e:
                logger.warning(f"  Thumbnail failed for {page_file}: {e}")
                draw.rectangle(
                    [x, y, x + cfg.thumb_width, y + cfg.thumb_height],
                    fill="#F0F0F0", outline=cfg.thumb_border_color,
                )

            # Draw label
            page_num = start_offset + idx + 1
            label = f"Page {page_num}"
            label_y = y + cfg.thumb_height + 4

            # Center the label text
            try:
                bbox = draw.textbbox((0, 0), label, font=font)
                tw = bbox[2] - bbox[0]
            except Exception:
                tw = len(label) * 7

            label_x = x + (cfg.thumb_width - tw) // 2
            draw.text((label_x, label_y), label, fill="#333333", font=font)

        return sheet

    def _get_font(self):
        """Try to load a decent font, fall back to Pillow default."""
        font_paths = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/TTF/DejaVuSans.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
        ]
        for fp in font_paths:
            if os.path.exists(fp):
                try:
                    return ImageFont.truetype(fp, self.config.label_font_size)
                except Exception:
                    continue

        try:
            return ImageFont.truetype("arial.ttf", self.config.label_font_size)
        except Exception:
            return ImageFont.load_default()


# ---------------------------------------------------------------------------
# Convenience function
# ---------------------------------------------------------------------------

def prepare_pdf(
    pdf_path: str,
    output_dir: Optional[str] = None,
    **config_kwargs,
) -> PrepResult:
    """
    One-call convenience function.

    Usage:
        result = prepare_pdf("big_document.pdf")
        result = prepare_pdf("scan.pdf", output_dir="./output", page_dpi=200)
    """
    config = PrepConfig(**config_kwargs)
    preparer = PDFPreparer(config)
    return preparer.prepare(pdf_path, output_dir)
