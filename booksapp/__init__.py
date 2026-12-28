"""Books catalog & analytics workspace.

Layers, each importable and testable on its own:

``config``     settings from Streamlit secrets / env
``models``     schema constants and result containers
``fetcher``    polite, retrying HTTP
``parsing``    HTML -> dict, no network
``normalize``  typing, validation, deduplication
``scraper``    orchestration + progress events
``storage``    SQLAlchemy upsert store + committed seed snapshot
``quality``    data-quality reporting
``analytics``  filters, pagination, aggregations
"""

__version__ = "2.0.0"
