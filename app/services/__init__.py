"""Services package for Podbye. Scan helpers must not import Qt on startup."""

__all__ = ["ScanWorker", "detect_entities"]


def __getattr__(name):
    if name == "ScanWorker":
        from app.services.scanner import ScanWorker
        return ScanWorker
    if name == "detect_entities":
        from app.services.entity_detector import detect_entities
        return detect_entities
    raise AttributeError(name)
