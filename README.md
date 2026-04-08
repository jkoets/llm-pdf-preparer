# PDF Preparer

Preprocess large PDFs into Claude-friendly packages for efficient LLM consumption.

Instead of dumping an entire PDF into a context window, this tool creates an index-and-dive workflow:

1. **Compressed PDF** - smaller version of the original
2. **Text file** - all extracted text with page markers (searchable, greppable)
3. **Contact sheets** - thumbnail overview grids showing ~30 pages each with labels
4. **Page images** - individual JPGs of each page for selective deep-dives

Give Claude the text file and contact sheets to skim, then he can pull specific page images for detailed examination - using a fraction of the context window compared to processing every page.

## Installation

### Basic (CLI + core pipeline)
```bash
pip install -e .
```

### With OCR support
```bash
pip install -e ".[ocr]"
# Also need tesseract installed on your system:
# Windows: choco install tesseract
# macOS:   brew install tesseract
# Ubuntu:  sudo apt install tesseract-ocr
```

### With MCP server
```bash
pip install -e ".[mcp]"
```

### Everything
```bash
pip install -e ".[all]"
```

### Optional system dependencies

- **Tesseract** - for OCR (required if PDFs are scanned/image-only)
- **Ghostscript** - for heavier PDF compression (optional, pymupdf handles basic compression)
- **ocrmypdf** - best-quality OCR pipeline, wraps tesseract+ghostscript: `pip install ocrmypdf`

## CLI Usage

### Process a single PDF
```bash
pdf-prep process document.pdf
pdf-prep process document.pdf -o ./output
pdf-prep process document.pdf --dpi 200 --ghostscript
```

### Batch process a folder
```bash
pdf-prep batch ./pdfs/
pdf-prep batch ./pdfs/ -o ./prepared/
```

### Check a prepared document
```bash
pdf-prep info ./document_prepared/
```

### All CLI options
```bash
pdf-prep process document.pdf \
  --dpi 150           \  # Page image DPI (default: 150)
  --quality 85        \  # JPEG quality (default: 85)
  --columns 5         \  # Contact sheet columns (default: 5)
  --rows 6            \  # Contact sheet rows (default: 6)
  --thumb-width 180   \  # Thumbnail width in px
  --max-width 1200    \  # Max page image width in px
  --no-compress       \  # Skip PDF compression
  --no-ocr            \  # Skip automatic OCR
  --ghostscript       \  # Use ghostscript for compression
  --gs-quality ebook  \  # GS quality: screen|ebook|printer|prepress
  --ocr-lang eng      \  # Tesseract language
```

## MCP Server Usage

### With Claude Desktop

Add to your Claude Desktop `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "pdf-preparer": {
      "command": "python",
      "args": ["-m", "pdf_preparer.mcp_server"],
      "env": {}
    }
  }
}
```

Or if installed as a package:

```json
{
  "mcpServers": {
    "pdf-preparer": {
      "command": "pdf-prep",
      "args": ["serve"]
    }
  }
}
```

### With Claude Code

```json
{
  "mcpServers": {
    "pdf-preparer": {
      "command": "pdf-prep",
      "args": ["serve", "--transport", "stdio"]
    }
  }
}
```

### Available MCP Tools

| Tool | Description |
|------|-------------|
| `prepare_pdf` | Run the full pipeline on a PDF file |
| `list_prepared_documents` | List all prepared documents in a directory |
| `get_contact_sheets` | Get contact sheet thumbnail overviews |
| `get_page_image` | Get a specific page image for detailed examination |
| `get_document_text` | Get extracted text, optionally filtered by page range |

### Typical MCP Workflow

1. **User uploads a large PDF** or points Claude to one on disk
2. Claude calls `prepare_pdf` with the file path
3. Claude calls `get_contact_sheets` to visually skim the document
4. Claude identifies pages of interest from the thumbnails
5. Claude calls `get_page_image` for specific pages that need detailed reading
6. Claude calls `get_document_text` with page ranges for searchable content

## Python API

```python
from pdf_preparer import prepare_pdf

# Basic usage
result = prepare_pdf("large_document.pdf")
print(result.summary())

# With options
result = prepare_pdf(
    "scan.pdf",
    output_dir="./output",
    page_dpi=200,
    ocr_if_needed=True,
    use_ghostscript=True,
)

# Access results
print(f"Pages: {result.page_count}")
print(f"Text file: {result.text_file}")
print(f"Contact sheets: {result.contact_sheets}")
print(f"Pages dir: {result.pages_dir}")
```

## Output Structure

```
document_prepared/
├── manifest.json                    # Metadata + paths for MCP server
├── document_compressed.pdf          # Size-reduced PDF
├── document_text.txt                # Extracted text with page markers
├── document_contact_001.jpg         # Contact sheet 1 (pages 1-30)
├── document_contact_002.jpg         # Contact sheet 2 (pages 31-60)
├── ...
└── pages/
    ├── page_0001.jpg
    ├── page_0002.jpg
    └── ...
```

## How It Works

LLMs don't need to see every page to understand a document.

By generating a text extract and visual contact sheets, the model can:
- Search the text for keywords and structure
- Visually scan 30 pages at a glance on each contact sheet
- Selectively load only the pages that matter

This trades a small upfront processing cost for massive context window savings on large documents.
