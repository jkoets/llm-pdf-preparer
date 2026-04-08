"""PDF Preparer - Preprocess large PDFs for efficient LLM consumption."""

from .core import PDFPreparer, PrepConfig, PrepResult, prepare_pdf

__all__ = ["PDFPreparer", "PrepConfig", "PrepResult", "prepare_pdf"]
__version__ = "0.1.0"
