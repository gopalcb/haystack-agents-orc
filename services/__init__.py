from config import ROOT_DIR as PROJECT_ROOT, STORAGE_DIR


# Use normal Python imports for modules in the hyphenated on-disk directory.
__path__.append(str(STORAGE_DIR))
