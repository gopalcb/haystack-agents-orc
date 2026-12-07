from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
STORAGE_DIR = PROJECT_ROOT / "storage-and-analytics"
# Use normal Python imports for modules in the hyphenated on-disk directory.
__path__.append(str(STORAGE_DIR))
