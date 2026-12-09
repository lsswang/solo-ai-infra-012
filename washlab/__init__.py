"""Wash-lab color test-strip calibration / evaluation / recheck pipeline."""

from .canon import (
    Canonical,
    normalize_reading,
    plateau_size,
    count_at_least,
    off_scale,
    consult_reference,
    risk_from_count,
    Risk,
)
from .reference import (
    ReferenceLibrary,
    ReferenceVersion,
    build_version,
    Uncalibrated,
)
from .engine import CalibrationEngine, ReadingResult

__all__ = [
    "Canonical", "normalize_reading", "plateau_size", "count_at_least",
    "off_scale", "consult_reference", "risk_from_count", "Risk",
    "ReferenceLibrary", "ReferenceVersion", "build_version", "Uncalibrated",
    "CalibrationEngine", "ReadingResult",
]
