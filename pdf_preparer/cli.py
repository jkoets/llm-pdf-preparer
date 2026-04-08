"""
PDF Preparer - Command Line Interface

Usage:
    pdf-prep process document.pdf [options]
    pdf-prep batch folder_of_pdfs/ [options]
    pdf-prep info prepared_output/
    pdf-prep serve [options]
"""

import argparse
import logging
import sys
from pathlib import Path

from .core import PDFPreparer, PrepConfig, prepare_pdf


def setup_logging(verbose: bool = False, use_stderr: bool = False):
    level = logging.DEBUG if verbose else logging.INFO
    stream = sys.stderr if use_stderr else sys.stdout
    logging.basicConfig(
        level=level,
        format="%(message)s",
        handlers=[logging.StreamHandler(stream)],
    )


def cmd_process(args):
    """Process a single PDF."""
    config_kwargs = {}

    # Start from a preset if specified
    if getattr(args, 'dense', False):
        config = PrepConfig.dense()
    else:
        config = PrepConfig()

    if args.dpi:
        config.page_dpi = args.dpi
    if args.quality:
        config.page_quality = args.quality
    if args.columns:
        config.sheet_columns = args.columns
    if args.rows:
        config.sheet_rows = args.rows
    if args.no_compress:
        config.compress_pdf = False
    if args.no_ocr:
        config.ocr_if_needed = False
    if args.ghostscript:
        config.use_ghostscript = True
    if args.gs_quality:
        config.gs_quality = args.gs_quality
    if args.ocr_lang:
        config.ocr_language = args.ocr_lang
    if args.thumb_width:
        config.thumb_width = args.thumb_width
    if args.max_width:
        config.page_max_width = args.max_width
    if args.tesseract_cmd:
        config.tesseract_cmd = args.tesseract_cmd

    preparer = PDFPreparer(config)
    result = preparer.prepare(args.pdf, output_dir=args.output)
    print()
    print(result.summary())
    print()


def cmd_batch(args):
    """Process all PDFs in a directory."""
    source_dir = Path(args.directory)
    if not source_dir.is_dir():
        print(f"Error: Not a directory: {source_dir}")
        sys.exit(1)

    pdfs = sorted(source_dir.glob("*.pdf"))
    if not pdfs:
        print(f"No PDF files found in {source_dir}")
        sys.exit(0)

    print(f"Found {len(pdfs)} PDF(s) to process\n")

    config_kwargs = {}
    if args.dpi:
        config_kwargs["page_dpi"] = args.dpi
    if args.no_compress:
        config_kwargs["compress_pdf"] = False
    if args.no_ocr:
        config_kwargs["ocr_if_needed"] = False

    config = PrepConfig(**config_kwargs)
    preparer = PDFPreparer(config)

    for i, pdf in enumerate(pdfs, 1):
        print(f"[{i}/{len(pdfs)}] {pdf.name}")
        try:
            out_dir = Path(args.output) / pdf.stem if args.output else None
            result = preparer.prepare(str(pdf), output_dir=str(out_dir) if out_dir else None)
            print(f"  ✓ {result.page_count} pages → {result.output_dir}\n")
        except Exception as e:
            print(f"  ✗ Failed: {e}\n")


def cmd_info(args):
    """Show info about a prepared document."""
    import json

    out_dir = Path(args.directory)
    manifest = out_dir / "manifest.json"

    if not manifest.exists():
        print(f"No manifest.json found in {out_dir}")
        print("This doesn't appear to be a pdf-prep output directory.")
        sys.exit(1)

    data = json.loads(manifest.read_text())
    print(f"Document: {Path(data.get('source_pdf', '')).name}")
    print(f"  ID:             {data.get('document_id', 'unknown')}")
    print(f"  Pages:          {data.get('page_count', 0)}")
    print(f"  Source size:    {data.get('source_size_mb', 0):.1f} MB")
    print(f"  Compressed:     {data.get('compressed_size_mb', 0):.1f} MB")
    print(f"  Text chars:     {data.get('text_chars', 0):,}")
    print(f"  OCR applied:    {'Yes' if data.get('was_ocrd') else 'No'}")
    print(f"  Contact sheets: {data.get('contact_sheet_count', 0)}")
    print(f"  Created:        {data.get('created_at', 'unknown')}")


def cmd_serve(args):
    """Start the MCP server."""
    from .mcp_server import run_server
    run_server(
        host=args.host,
        port=args.port,
        transport=args.transport,
    )


def main():
    parser = argparse.ArgumentParser(
        prog="pdf-prep",
        description="Prepare large PDFs for efficient LLM consumption",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose output")
    subparsers = parser.add_subparsers(dest="command", help="Available commands")

    # --- process ---
    p_proc = subparsers.add_parser("process", help="Process a single PDF")
    p_proc.add_argument("pdf", help="Path to PDF file")
    p_proc.add_argument("-o", "--output", help="Output directory")
    p_proc.add_argument("--dpi", type=int, help="Page image DPI (default: 150)")
    p_proc.add_argument("--quality", type=int, help="JPEG quality 1-100 (default: 85)")
    p_proc.add_argument("--columns", type=int, help="Contact sheet columns (default: 5)")
    p_proc.add_argument("--rows", type=int, help="Contact sheet rows (default: 6)")
    p_proc.add_argument("--thumb-width", type=int, help="Thumbnail width px (default: 180)")
    p_proc.add_argument("--max-width", type=int, help="Max page image width px (default: 1200)")
    p_proc.add_argument("--no-compress", action="store_true", help="Skip PDF compression")
    p_proc.add_argument("--no-ocr", action="store_true", help="Skip automatic OCR")
    p_proc.add_argument("--dense", action="store_true",
                        help="Larger thumbnails in 3x4 grid (better for text-heavy docs)")
    p_proc.add_argument("--ghostscript", action="store_true", help="Use ghostscript for compression")
    p_proc.add_argument("--gs-quality", choices=["screen", "ebook", "printer", "prepress"])
    p_proc.add_argument("--ocr-lang", help="Tesseract language (default: eng)")
    p_proc.add_argument("--tesseract-cmd",
                        help="Path to tesseract executable (auto-detected if not set)")
    p_proc.set_defaults(func=cmd_process)

    # --- batch ---
    p_batch = subparsers.add_parser("batch", help="Process all PDFs in a directory")
    p_batch.add_argument("directory", help="Directory containing PDFs")
    p_batch.add_argument("-o", "--output", help="Output base directory")
    p_batch.add_argument("--dpi", type=int, help="Page image DPI")
    p_batch.add_argument("--no-compress", action="store_true")
    p_batch.add_argument("--no-ocr", action="store_true")
    p_batch.set_defaults(func=cmd_batch)

    # --- info ---
    p_info = subparsers.add_parser("info", help="Show info about prepared output")
    p_info.add_argument("directory", help="Prepared output directory")
    p_info.set_defaults(func=cmd_info)

    # --- serve ---
    p_serve = subparsers.add_parser("serve", help="Start MCP server")
    p_serve.add_argument("--host", default="localhost", help="Server host")
    p_serve.add_argument("--port", type=int, default=3100, help="Server port")
    p_serve.add_argument(
        "--transport", choices=["stdio", "sse"], default="stdio",
        help="MCP transport (default: stdio for Claude Desktop)"
    )
    p_serve.set_defaults(func=cmd_serve)

    args = parser.parse_args()

    # MCP stdio servers must keep stdout clean for JSON-RPC — log to stderr
    use_stderr = (args.command == "serve")
    setup_logging(args.verbose, use_stderr=use_stderr)

    if not args.command:
        parser.print_help()
        sys.exit(0)

    args.func(args)


if __name__ == "__main__":
    main()
