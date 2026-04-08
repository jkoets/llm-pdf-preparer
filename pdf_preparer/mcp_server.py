"""
PDF Preparer - MCP Server

Exposes the PDF preparation pipeline as MCP tools that Claude
(or any MCP-compatible client) can call:

  - prepare_pdf: Run the full pipeline on a PDF
  - list_prepared: List all prepared documents
  - get_page_image: Get a specific page image (base64)
  - get_document_text: Get extracted text from a prepared document
  - get_contact_sheets: Get contact sheet image(s) (base64)

Transport options:
  - stdio: For Claude Desktop / Claude Code (default)
  - sse: For network-based MCP clients
"""

import asyncio
import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Optional

logger = logging.getLogger("pdf_preparer.mcp")

# We'll do the MCP import inside run_server so the core module
# doesn't hard-depend on the mcp package.


def _resolve_manifest_paths(data: dict, manifest_dir: Path) -> dict:
    """Resolve relative paths in a manifest back to absolute paths."""
    output_dir = data.get("output_dir", "")
    if output_dir:
        base = Path(output_dir)
        # If output_dir itself doesn't exist, use the manifest's actual directory
        if not base.exists():
            base = manifest_dir
            data["output_dir"] = str(base)
    else:
        base = manifest_dir

    for key in ("compressed_pdf", "text_file", "pages_dir"):
        val = data.get(key, "")
        if val and not Path(val).is_absolute():
            data[key] = str(base / val)

    if data.get("contact_sheets"):
        resolved = []
        for s in data["contact_sheets"]:
            if s and not Path(s).is_absolute():
                resolved.append(str(base / s))
            else:
                resolved.append(s)
        data["contact_sheets"] = resolved

    return data


def _find_prepared_dirs(search_roots: Optional[list[str]] = None) -> dict[str, dict]:
    """Scan for prepared document directories by looking for manifest.json files."""
    if search_roots is None:
        search_roots = [os.getcwd()]

    documents = {}
    for root in search_roots:
        root_path = Path(root)
        if not root_path.exists():
            continue
        for manifest in root_path.rglob("manifest.json"):
            try:
                data = json.loads(manifest.read_text())
                doc_id = data.get("document_id", "")
                if doc_id:
                    data = _resolve_manifest_paths(data, manifest.parent)
                    documents[doc_id] = data
            except Exception:
                continue
    return documents


def _read_image_as_base64(path: str) -> str:
    """Read an image file and return base64-encoded string."""
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode("utf-8")


def run_server(
    host: str = "localhost",
    port: int = 3100,
    transport: str = "stdio",
    search_roots: Optional[list[str]] = None,
):
    """Start the MCP server."""
    try:
        from mcp.server import Server
        from mcp.server.stdio import stdio_server
        from mcp.types import Tool, TextContent, ImageContent
    except ImportError:
        print("Error: MCP server requires the 'mcp' package.")
        print("Install it with: pip install mcp")
        sys.exit(1)

    from .core import PDFPreparer, PrepConfig

    server = Server("pdf-preparer")

    # Track prepared documents and configurable search paths
    _search_roots = search_roots or [os.getcwd()]

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                name="prepare_pdf",
                description=(
                    "Process a PDF file into a Claude-friendly package: compressed PDF, "
                    "extracted text, individual page JPGs, and contact sheet thumbnails. "
                    "Returns a summary of what was created. Use this first, then use "
                    "get_contact_sheets to visually skim pages and get_page_image to "
                    "deep-dive into specific pages."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "pdf_path": {
                            "type": "string",
                            "description": "Absolute path to the PDF file to prepare",
                        },
                        "output_dir": {
                            "type": "string",
                            "description": "Optional output directory (default: alongside source PDF)",
                        },
                        "page_dpi": {
                            "type": "integer",
                            "description": "DPI for page images (default: 150). Higher = more detail but larger files.",
                            "default": 150,
                        },
                        "ocr_if_needed": {
                            "type": "boolean",
                            "description": "Auto-OCR if no embedded text detected (default: true)",
                            "default": True,
                        },
                        "contact_sheet_mode": {
                            "type": "string",
                            "enum": ["overview", "dense"],
                            "description": (
                                "Contact sheet layout preset. 'overview' (default): 5x6 grid, "
                                "30 pages/sheet — good for visually distinct pages. 'dense': "
                                "3x4 grid, 12 pages/sheet with larger thumbnails — better for "
                                "text-heavy documents where you need to read headings."
                            ),
                            "default": "overview",
                        },
                        "tesseract_cmd": {
                            "type": "string",
                            "description": (
                                "Path to tesseract executable. Auto-detected from PATH and "
                                "common install locations if not set."
                            ),
                        },
                    },
                    "required": ["pdf_path"],
                },
            ),
            Tool(
                name="list_prepared_documents",
                description=(
                    "List all PDF documents that have been prepared by the pipeline. "
                    "Returns document IDs, page counts, and output paths."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "search_dir": {
                            "type": "string",
                            "description": "Directory to search for prepared documents (default: current directory)",
                        },
                    },
                },
            ),
            Tool(
                name="get_contact_sheets",
                description=(
                    "Get the contact sheet thumbnail overview(s) for a prepared document. "
                    "Each contact sheet shows ~30 page thumbnails with labels, letting you "
                    "visually scan the document to decide which pages to examine in detail."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "document_id": {
                            "type": "string",
                            "description": "Document ID from prepare_pdf or list_prepared_documents",
                        },
                        "prepared_dir": {
                            "type": "string",
                            "description": "Path to the prepared output directory (alternative to document_id)",
                        },
                        "sheet_number": {
                            "type": "integer",
                            "description": "Specific sheet number (1-based). Omit to get all sheets.",
                        },
                    },
                },
            ),
            Tool(
                name="get_page_image",
                description=(
                    "Get the full-resolution image of a specific page from a prepared document. "
                    "Use after reviewing contact sheets to deep-dive into pages of interest."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "document_id": {
                            "type": "string",
                            "description": "Document ID from prepare_pdf or list_prepared_documents",
                        },
                        "prepared_dir": {
                            "type": "string",
                            "description": "Path to the prepared output directory (alternative to document_id)",
                        },
                        "page_number": {
                            "type": "integer",
                            "description": "Page number (1-based)",
                        },
                    },
                    "required": ["page_number"],
                },
            ),
            Tool(
                name="get_document_text",
                description=(
                    "Get the extracted text content from a prepared document. "
                    "Returns the full text with page markers. Use for searching, "
                    "summarizing, or finding specific content."
                ),
                inputSchema={
                    "type": "object",
                    "properties": {
                        "document_id": {
                            "type": "string",
                            "description": "Document ID from prepare_pdf or list_prepared_documents",
                        },
                        "prepared_dir": {
                            "type": "string",
                            "description": "Path to the prepared output directory (alternative to document_id)",
                        },
                        "page_range": {
                            "type": "string",
                            "description": "Optional page range like '1-5' or '3,7,12'. Omit for full text.",
                        },
                    },
                },
            ),
        ]

    def _resolve_manifest(document_id: Optional[str] = None, prepared_dir: Optional[str] = None) -> dict:
        """Find a document's manifest by ID or directory path."""
        if prepared_dir:
            manifest_path = Path(prepared_dir) / "manifest.json"
            if manifest_path.exists():
                data = json.loads(manifest_path.read_text())
                return _resolve_manifest_paths(data, manifest_path.parent)
            raise FileNotFoundError(f"No manifest.json in {prepared_dir}")

        if document_id:
            docs = _find_prepared_dirs(_search_roots)
            if document_id in docs:
                return docs[document_id]  # Already resolved by _find_prepared_dirs
            raise FileNotFoundError(
                f"Document '{document_id}' not found. "
                f"Searched: {', '.join(_search_roots)}"
            )

        raise ValueError("Provide either document_id or prepared_dir")

    @server.call_tool()
    async def call_tool(name: str, arguments: dict):
        try:
            if name == "prepare_pdf":
                return await _handle_prepare(arguments)
            elif name == "list_prepared_documents":
                return await _handle_list(arguments)
            elif name == "get_contact_sheets":
                return await _handle_contact_sheets(arguments)
            elif name == "get_page_image":
                return await _handle_page_image(arguments)
            elif name == "get_document_text":
                return await _handle_text(arguments)
            else:
                return [TextContent(type="text", text=f"Unknown tool: {name}")]
        except Exception as e:
            return [TextContent(type="text", text=f"Error: {e}")]

    async def _handle_prepare(args: dict):
        pdf_path = args["pdf_path"]
        output_dir = args.get("output_dir")

        # Start from preset
        mode = args.get("contact_sheet_mode", "overview")
        if mode == "dense":
            config = PrepConfig.dense()
        else:
            config = PrepConfig.overview()

        # Apply overrides
        if "page_dpi" in args:
            config.page_dpi = args["page_dpi"]
        if "ocr_if_needed" in args:
            config.ocr_if_needed = args["ocr_if_needed"]
        if "tesseract_cmd" in args:
            config.tesseract_cmd = args["tesseract_cmd"]

        preparer = PDFPreparer(config)

        # Run in thread pool since it's CPU-bound
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            None, preparer.prepare, pdf_path, output_dir
        )

        # Add to search roots
        if result.output_dir and result.output_dir not in _search_roots:
            parent = str(Path(result.output_dir).parent)
            if parent not in _search_roots:
                _search_roots.append(parent)

        return [TextContent(type="text", text=result.summary())]

    async def _handle_list(args: dict):
        search_dir = args.get("search_dir")
        roots = [search_dir] if search_dir else _search_roots

        docs = _find_prepared_dirs(roots)
        if not docs:
            return [TextContent(
                type="text",
                text=f"No prepared documents found in: {', '.join(roots)}"
            )]

        lines = [f"Found {len(docs)} prepared document(s):\n"]
        for doc_id, data in docs.items():
            lines.append(
                f"  {doc_id}: {data.get('page_count', '?')} pages, "
                f"{data.get('compressed_size_mb', 0):.1f}MB, "
                f"dir: {data.get('output_dir', '?')}"
            )
        return [TextContent(type="text", text="\n".join(lines))]

    async def _handle_contact_sheets(args: dict):
        manifest = _resolve_manifest(
            args.get("document_id"), args.get("prepared_dir")
        )
        sheets = manifest.get("contact_sheets", [])
        if not sheets:
            return [TextContent(type="text", text="No contact sheets found for this document.")]

        sheet_num = args.get("sheet_number")
        if sheet_num:
            if sheet_num < 1 or sheet_num > len(sheets):
                return [TextContent(
                    type="text",
                    text=f"Sheet {sheet_num} not found. Available: 1-{len(sheets)}"
                )]
            sheets = [sheets[sheet_num - 1]]

        content = []
        for i, sheet_path in enumerate(sheets):
            if not Path(sheet_path).exists():
                content.append(TextContent(
                    type="text", text=f"Contact sheet file missing: {sheet_path}"
                ))
                continue

            b64 = _read_image_as_base64(sheet_path)
            content.append(ImageContent(
                type="image",
                data=b64,
                mimeType="image/jpeg",
            ))
            content.append(TextContent(
                type="text",
                text=f"Contact sheet {i + 1} of {len(manifest.get('contact_sheets', []))}",
            ))

        return content

    async def _handle_page_image(args: dict):
        manifest = _resolve_manifest(
            args.get("document_id"), args.get("prepared_dir")
        )
        page_num = args["page_number"]
        pages_dir = Path(manifest.get("pages_dir", ""))

        page_file = pages_dir / f"page_{page_num:04d}.jpg"
        if not page_file.exists():
            return [TextContent(
                type="text",
                text=f"Page {page_num} not found. Document has {manifest.get('page_count', '?')} pages."
            )]

        b64 = _read_image_as_base64(str(page_file))
        return [
            ImageContent(type="image", data=b64, mimeType="image/jpeg"),
            TextContent(type="text", text=f"Page {page_num} of {manifest.get('page_count', '?')}"),
        ]

    async def _handle_text(args: dict):
        manifest = _resolve_manifest(
            args.get("document_id"), args.get("prepared_dir")
        )
        text_file = manifest.get("text_file", "")
        if not text_file or not Path(text_file).exists():
            return [TextContent(type="text", text="Text file not found.")]

        full_text = Path(text_file).read_text(encoding="utf-8")

        page_range = args.get("page_range")
        if page_range:
            # Parse page range like "1-5" or "3,7,12"
            pages = _parse_page_range(page_range)
            sections = full_text.split("--- Page ")
            filtered = []
            for section in sections:
                if not section.strip():
                    continue
                try:
                    pnum = int(section.split(" ---")[0].strip())
                    if pnum in pages:
                        filtered.append(f"--- Page {section}")
                except (ValueError, IndexError):
                    continue

            if filtered:
                return [TextContent(type="text", text="\n\n".join(filtered))]
            else:
                return [TextContent(
                    type="text",
                    text=f"No text found for pages: {page_range}"
                )]

        return [TextContent(type="text", text=full_text)]

    def _parse_page_range(range_str: str) -> set[int]:
        """Parse '1-5' or '3,7,12' or '1-3,7,10-12' into a set of page numbers."""
        pages = set()
        for part in range_str.split(","):
            part = part.strip()
            if "-" in part:
                start, end = part.split("-", 1)
                pages.update(range(int(start), int(end) + 1))
            else:
                pages.add(int(part))
        return pages

    # --- Run the server ---
    async def _run():
        if transport == "stdio":
            async with stdio_server() as (read_stream, write_stream):
                await server.run(read_stream, write_stream, server.create_initialization_options())
        elif transport == "sse":
            from mcp.server.sse import SseServerTransport
            from starlette.applications import Starlette
            from starlette.routing import Route
            import uvicorn

            sse = SseServerTransport("/messages")

            async def handle_sse(request):
                async with sse.connect_sse(
                    request.scope, request.receive, request._send
                ) as streams:
                    await server.run(
                        streams[0], streams[1],
                        server.create_initialization_options()
                    )

            app = Starlette(routes=[
                Route("/sse", endpoint=handle_sse),
                Route("/messages", endpoint=sse.handle_post_message, methods=["POST"]),
            ])
            uvicorn.run(app, host=host, port=port)
        else:
            print(f"Unknown transport: {transport}")
            sys.exit(1)

    logger.info(f"Starting PDF Preparer MCP server ({transport})")
    asyncio.run(_run())


if __name__ == "__main__":
    """Allow running directly: python -m pdf_preparer.mcp_server"""
    import argparse

    parser = argparse.ArgumentParser(description="PDF Preparer MCP Server")
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", type=int, default=3100)
    parser.add_argument("--transport", choices=["stdio", "sse"], default="stdio")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s",
                        handlers=[logging.StreamHandler(sys.stderr)])
    run_server(host=args.host, port=args.port, transport=args.transport)
